"""Quels ordres d'ouverture en attente annuler sur un compte XM, sous quel motif, et lesquels ont disparu (ADR 0058, § 8
et 10)."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest
from structlog.testing import capture_logs

from tests.control_service_support import A
from tests.unit.test_control_commands import BINDING
from tests.unit.test_control_exit_issuance import resting
from tests.unit.test_exits_under_the_stop_fake_broker import signed
from traderia.control_service.repeated_alerts import REPEAT
from traderia.control_service.resting_orders import RestingOrders, certain_rest
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import ManagementAction, ManagementReason
from traderia.core.ids import uuid7
from traderia.core.ports import BrokerOrder, FixedClock, OrderState
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

R = ManagementReason
CANCEL = ManagementAction.CANCEL_PENDING
OURS = resting()
FOREIGN = replace(OURS, ticket=OURS.ticket + 1, magic=BINDING.magic + 1)
VOLUME = OURS.volume_initial


class Bench:
    def __init__(self) -> None:
        self.clock, self.now = FixedClock(signed(R.PENDING_EXPIRY, CANCEL, None).created_at), 1000.0
        self.emergency = False
        self.written: list[ManagementCommand] = []
        self.unread = False
        self.reads = 0
        self.orders = RestingOrders(
            account_ref=A,
            magic=BINDING.magic,
            emergency=lambda: self.emergency,
            signed=self.read,
            clock=self.clock,
            monotonic=lambda: self.now,
        )

    def read(self) -> list[ManagementCommand]:
        self.reads += 1
        if self.unread:
            raise CommandJournalError("base illisible")
        return self.written

    def reasons(self) -> dict[int | None, ManagementReason | None]:
        return {
            one.order_ticket: self.orders.reason(one.order_ticket)
            for one in self.orders.due()
            if one.order_ticket is not None
        }


@pytest.fixture
def bench() -> Bench:
    return Bench()


def events(logs: object) -> list[str]:
    assert isinstance(logs, list)
    return [str(log["event"]) for log in logs]


def test_without_a_stop_no_order_is_cancelled(bench: Bench) -> None:
    with capture_logs() as logs:
        bench.orders.decide((OURS, FOREIGN), stopping=False)
    assert bench.orders.due() == () and events(logs) == []


def test_a_requested_stop_cancels_ours_and_only_says_the_others(bench: Bench) -> None:
    with capture_logs() as logs:
        bench.orders.decide((OURS, FOREIGN), stopping=True)
    assert bench.reasons() == {OURS.ticket: R.PENDING_EXPIRY}
    assert [log["order_tickets"] for log in logs if log["event"] == "resting_orders.foreign"] == [[FOREIGN.ticket]]


def test_the_emergency_stop_cancels_every_order(bench: Bench) -> None:
    bench.emergency = True
    with capture_logs() as logs:
        bench.orders.decide((OURS, FOREIGN), stopping=False)
    assert bench.reasons() == {OURS.ticket: R.KILL_SWITCH, FOREIGN.ticket: R.KILL_SWITCH}
    assert events(logs) == []


def test_a_requested_stop_never_waits_for_the_copy_of_the_emergency_stop(bench: Bench) -> None:
    bench.emergency = True
    bench.orders.decide((OURS, FOREIGN), stopping=True)
    assert bench.reasons() == {OURS.ticket: R.PENDING_EXPIRY, FOREIGN.ticket: R.KILL_SWITCH}


def test_an_emergency_stop_lifted_cancels_nothing_more(bench: Bench) -> None:
    bench.emergency = True
    bench.orders.decide((OURS, FOREIGN), stopping=False)
    bench.emergency = False
    bench.orders.decide((OURS, FOREIGN), stopping=False)
    assert bench.orders.due() == () and bench.orders.reason(OURS.ticket) is None


def test_an_order_gone_stays_due_since_the_same_instant_until_its_fate_is_proven(bench: Bench) -> None:
    """Il a pu s'exécuter : il n'y a plus rien à annuler, mais rien n'est fini."""
    second = replace(OURS, ticket=OURS.ticket + 5)
    bench.orders.decide((OURS, second), stopping=True)
    before = bench.orders.due()
    bench.clock.advance(60)
    bench.orders.decide((OURS,), stopping=True)
    assert bench.orders.due() == before and bench.orders.vanished() == {second.ticket}
    assert bench.orders.reason(second.ticket) is None and bench.orders.reason(OURS.ticket) is R.PENDING_EXPIRY
    assert bench.orders.over(second.ticket) is True
    bench.orders.decide((OURS,), stopping=True)
    assert [one.order_ticket for one in bench.orders.due()] == [OURS.ticket] and bench.orders.vanished() == set()


def test_an_order_of_another_program_seen_during_a_stop_is_followed_too(bench: Bench) -> None:
    """Il ne s'annule pas, mais il a pu ouvrir une position."""
    bench.orders.decide((FOREIGN,), stopping=True)
    assert bench.orders.due() == ()
    bench.orders.decide((), stopping=True)
    assert bench.orders.vanished() == {FOREIGN.ticket}
    assert [one.order_ticket for one in bench.orders.due()] == [FOREIGN.ticket]


@pytest.mark.parametrize("emergency", [False, True], ids=["arret-demande", "arret-d-urgence"])
def test_an_order_seen_just_before_the_stop_and_gone_at_its_first_pass_is_followed(
    bench: Bench, emergency: bool
) -> None:
    """Il a pu s'exécuter entre les deux lectures : personne ne l'a vu pendant l'arrêt."""
    bench.orders.decide((OURS, FOREIGN), stopping=False)
    bench.emergency = emergency
    bench.orders.decide((), stopping=not emergency)
    assert bench.orders.vanished() == {OURS.ticket, FOREIGN.ticket}
    assert bench.orders.over(OURS.ticket) is True and bench.orders.over(FOREIGN.ticket) is True
    bench.orders.decide((), stopping=not emergency)
    assert bench.orders.vanished() == set()


def test_an_order_seen_without_any_stop_is_not_followed(bench: Bench) -> None:
    bench.orders.decide((OURS, FOREIGN), stopping=False)
    bench.orders.decide((), stopping=False)
    assert bench.orders.vanished() == set() and bench.orders.due() == ()


def test_an_order_seen_again_is_cancelled_again(bench: Bench) -> None:
    """La liste d'un passage pouvait être incomplète."""
    for orders in ((OURS,), (), (OURS,)):
        bench.orders.decide(orders, stopping=True)
    assert bench.orders.vanished() == set() and bench.reasons() == {OURS.ticket: R.PENDING_EXPIRY}


# --- un reste incertain -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("state", "left", "certain"),
    [
        pytest.param(OrderState.PLACED, VOLUME, True, id="placed-whole"),
        pytest.param(OrderState.PARTIAL, VOLUME / 2, True, id="partial-rest"),
        pytest.param(OrderState.STARTED, VOLUME, False, id="not-yet-accepted"),
        pytest.param(OrderState.PLACED, VOLUME / 2, False, id="placed-but-smaller"),
        pytest.param(OrderState.PARTIAL, VOLUME, False, id="partial-but-whole"),
        pytest.param(OrderState.PARTIAL, Decimal(0), False, id="nothing-left"),
        pytest.param(OrderState.CANCELED, VOLUME, False, id="already-over"),
    ],
)
def test_only_a_certain_rest_is_due(bench: Bench, state: OrderState, left: Decimal, certain: bool) -> None:
    order = replace(OURS, state=state, volume_current=left)
    with capture_logs() as logs:
        bench.orders.decide((order,), stopping=True)
    assert certain_rest(order) is certain
    assert bool(bench.orders.due()) is certain
    assert ("resting_orders.uncertain" in events(logs)) is not certain


def test_an_uncertain_order_hides_no_other(bench: Bench) -> None:
    uncertain = replace(OURS, ticket=OURS.ticket + 5, state=OrderState.STARTED)
    bench.orders.decide((uncertain, OURS), stopping=True)
    assert bench.reasons() == {OURS.ticket: R.PENDING_EXPIRY}


def test_an_alert_is_said_again_and_its_end_too(bench: Bench) -> None:
    uncertain: BrokerOrder = replace(OURS, state=OrderState.STARTED)
    with capture_logs() as logs:
        for _ in range(3):
            bench.orders.decide((uncertain,), stopping=True)
        bench.now += REPEAT.total_seconds()
        bench.orders.decide((uncertain,), stopping=True)
        bench.orders.decide((OURS,), stopping=True)
    assert events(logs) == ["resting_orders.uncertain"] * 2 + ["resting_orders.cleared"]


# --- après un redémarrage ---------------------------------------------------------------------------------------------


def test_a_cancellation_already_signed_is_still_due_after_a_restart(bench: Bench) -> None:
    before = signed(R.PENDING_EXPIRY, CANCEL, None)
    assert before.order_ticket == OURS.ticket
    bench.written = [before]
    other = replace(OURS, ticket=OURS.ticket + 5)
    bench.orders.decide((OURS, other, FOREIGN), stopping=False)
    assert bench.reasons() == {OURS.ticket: R.PENDING_EXPIRY}


def test_one_signed_under_an_emergency_stop_is_not_carried_over(bench: Bench) -> None:
    """Cet arrêt se relit à chaque passage. Levé par le propriétaire, il n'annule plus rien."""
    bench.written = [signed(R.KILL_SWITCH, CANCEL, uuid7())]
    bench.orders.decide((OURS,), stopping=False)
    assert bench.orders.due() == ()


@pytest.mark.parametrize("reason", [R.PENDING_EXPIRY, R.KILL_SWITCH])
def test_after_a_restart_the_fate_of_an_order_that_carries_a_cancellation_is_sought(
    bench: Bench, reason: ManagementReason
) -> None:
    """Refusée parce que l'ordre venait de s'exécuter, puis le programme meurt : le suivant ne croit pas le compte
    vide."""
    before = signed(reason, CANCEL, uuid7() if reason is R.KILL_SWITCH else None)
    bench.written = [before]
    bench.orders.decide((), stopping=False)
    (due,) = bench.orders.due()
    assert (due.order_ticket, due.due_since) == (before.order_ticket, before.created_at)
    assert bench.orders.over(OURS.ticket) is False  # jamais vu en attente par ce programme
    bench.orders.decide((), stopping=False)
    assert bench.orders.due() == ()


def test_the_base_is_read_once(bench: Bench) -> None:
    for orders in ((), (FOREIGN,), (OURS,)):
        bench.orders.decide(orders, stopping=False)
    assert bench.reads == 1


def test_an_unreadable_base_keeps_what_is_already_due_and_is_read_again(bench: Bench) -> None:
    bench.unread = True
    with pytest.raises(CommandJournalError):
        bench.orders.decide((OURS,), stopping=True)
    assert bench.reasons() == {OURS.ticket: R.PENDING_EXPIRY}
    bench.unread = False
    bench.orders.decide((OURS,), stopping=True)
    assert bench.reads == 2
