"""A close left ``UNKNOWN`` is reconciled before anything else: never a second blind close (FakeBroker only).

The exit follow-up (``traderia.control.exits.next_step``) advises; the bench applies the advice as the control service
will: it reads the positions, reconciles the last command from the broker history (a deal carrying the command's
comment, or none), and prepares a new close only on ``ISSUE``, on the position read again. At every step the exposure
never grows, never changes side, and no request names more than what remains.

What this does not prove: how XM reports a close whose answer was lost (H-XM-CLOSE-BY-TICKET, ``xm-facts.md``).
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest

from tests.unit.test_mt5_repeated_close import CLOSE, HELD, PARTIAL, SIDES, Bench, refusal
from traderia.control.exits import CommandReading, ExitDuty, ExitStep, IssuedExit, PositionsReading, next_step
from traderia.core.contracts import Side
from traderia.core.contracts.enums import CommandStatus, ManagementReason
from traderia.core.ports import BrokerOutcomeUnknownError, BrokerRequest, TradeRetcode
from traderia.mt5.fake_broker import LoseResponse, Timeout

pytestmark = pytest.mark.unit


class Follow:
    """One exit duty on the bench's position, its commands and the gateway journal, as the control service keeps
    them."""

    def __init__(self, bench: Bench) -> None:
        self.bench = bench
        self.duty = ExitDuty(
            account_ref="xm-demo-a",
            position_ticket=bench.ticket,
            reason=ManagementReason.MISSING_STOP,
            commands=(),
        )
        self.journal: dict[UUID, CommandReading] = {}
        self.sent: dict[UUID, BrokerRequest] = {}
        self.exposures: list[Decimal] = [bench.held()]

    def positions(self) -> PositionsReading:
        return PositionsReading(
            at=self.bench.clock.now(), tickets=frozenset(p.ticket for p in self.bench.broker.positions())
        )

    def advice(self) -> ExitStep:
        return next_step(self.duty, positions=self.positions(), read=self.journal.get, now=self.bench.clock.now()).step

    def issue(self, *, part: Decimal | None = None, lose: LoseResponse | Timeout | None = None) -> BrokerRequest:
        """A new command, under a new identifier, built on the position read now; its outcome goes to the journal."""
        held = self.bench.held()
        command = (
            self.bench.signed(CLOSE, volume=held)
            if part is None
            else self.bench.signed(PARTIAL, volume=held, part=part)
        )
        request = self.bench.prepare(command)
        assert request.volume is not None and request.volume <= held  # never above what remains
        command_id = uuid4()
        self.duty = ExitDuty(
            account_ref=self.duty.account_ref,
            position_ticket=self.duty.position_ticket,
            reason=self.duty.reason,
            commands=(
                *self.duty.commands,
                IssuedExit(command_id=command_id, expires_at=self.bench.clock.now() + timedelta(seconds=30)),
            ),
        )
        self.sent[command_id] = request
        if lose is not None:
            self.bench.broker.script_send(lose)
        status = CommandStatus.UNKNOWN
        try:
            result = self.bench.broker.send(request)
        except BrokerOutcomeUnknownError:
            pass
        else:
            if result.known_retcode is not TradeRetcode.TIMEOUT:
                status = CommandStatus.FILLED if result.executed else CommandStatus.REJECTED
        self.journal[command_id] = CommandReading(status=status, at=self.bench.clock.now(), reason="send")
        self.check()
        return request

    def reconcile(self) -> CommandStatus:
        """Settles the last command from the broker history: a deal with its comment, or none."""
        command_id = self.duty.commands[-1].command_id
        comment = self.sent[command_id].comment
        deals = self.bench.broker.history_deals(0, 2**31, comment=comment)
        status = CommandStatus.FILLED if deals else CommandStatus.FAILED
        self.bench.clock.advance(1)
        self.journal[command_id] = CommandReading(status=status, at=self.bench.clock.now(), reason="reconciled")
        return status

    def check(self) -> None:
        held = self.bench.held()
        assert held <= self.exposures[-1]  # the exposure after a close is never greater than before
        assert self.bench.opposite() == ()
        assert all(p.ticket == self.bench.ticket for p in self.bench.broker.positions())
        self.exposures.append(held)


@SIDES
def test_a_lost_answer_on_an_executed_close_ends_the_exit_without_a_second_close(side: Side) -> None:
    follow = Follow(Bench(side))
    assert follow.advice() is ExitStep.ISSUE
    follow.issue(lose=LoseResponse())
    sends = follow.bench.broker.send_count
    assert follow.advice() is ExitStep.DONE  # the position is gone: no reconciliation needed to stop
    assert follow.bench.broker.send_count == sends


@SIDES
def test_an_unknown_close_that_did_not_execute_is_reconciled_before_a_new_one(side: Side) -> None:
    follow = Follow(Bench(side))
    follow.issue(lose=Timeout(executed=False))
    sends = follow.bench.broker.send_count
    for _ in range(3):  # however often it is asked, an unknown outcome never gives a second close
        assert follow.advice() is ExitStep.RECONCILE
        follow.bench.clock.advance(5)
    assert follow.bench.broker.send_count == sends
    assert follow.reconcile() is CommandStatus.FAILED
    assert follow.advice() is ExitStep.WAIT  # the retry waits its delay
    follow.bench.clock.advance(1)
    assert follow.advice() is ExitStep.ISSUE
    request = follow.issue()
    assert request.volume == HELD
    assert follow.advice() is ExitStep.DONE
    assert follow.bench.broker.send_count == sends + 1


@SIDES
def test_an_unknown_close_that_did_execute_late_is_never_followed_by_a_blind_one(side: Side) -> None:
    """Unknown, still visible, then executed: the reconciliation finds it and nothing else leaves."""
    follow = Follow(Bench(side))
    follow.issue(lose=Timeout(executed=True))
    assert follow.advice() is ExitStep.DONE
    assert follow.bench.broker.positions() == ()


@SIDES
def test_an_unknown_partial_close_leaves_only_the_remainder_to_close(side: Side) -> None:
    follow = Follow(Bench(side))
    part = Decimal("0.02")
    follow.issue(part=part, lose=LoseResponse())
    sends = follow.bench.broker.send_count
    assert follow.advice() is ExitStep.RECONCILE  # still open, smaller: unknown until reconciled
    assert refusal(follow.bench, follow.bench.signed(CLOSE, volume=HELD)) == "POSITION_CHANGED"
    assert follow.bench.broker.send_count == sends
    assert follow.reconcile() is CommandStatus.FILLED
    assert follow.advice() is ExitStep.ISSUE  # still open after a fill: a new exit, on the position read again
    request = follow.issue()
    assert request.volume == HELD - part
    assert follow.advice() is ExitStep.DONE
    assert follow.exposures == [HELD, HELD - part, Decimal(0)]


def test_the_follow_up_bench_records_what_was_sent() -> None:
    """Guard: a lost answer executes and an unexecuted timeout does not, on this fake broker."""
    executed, kept = Follow(Bench()), Follow(Bench())
    executed.issue(lose=LoseResponse())
    kept.issue(lose=Timeout(executed=False))
    assert executed.bench.held() == 0 and kept.bench.held() == HELD
    assert [r.status for r in (*executed.journal.values(), *kept.journal.values())] == [CommandStatus.UNKNOWN] * 2
