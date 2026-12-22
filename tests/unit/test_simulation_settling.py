"""Issues inconnues d'une session simulée : relues chez le courtier, écrites, puis seulement libérées."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.dispatch_support import cancelling, closing, entry, moving_stop, partial_closing, pending_entry
from tests.factories import NOW
from tests.fake_broker_support import make_broker
from tests.mt5_support import AuditTrail
from tests.simulation_support import scope
from traderia.control.simulation import SimulationScopeError
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ids import uuid7
from traderia.core.ports import BrokerOrder, FixedClock
from traderia.mt5 import simulation_settling
from traderia.mt5.dispatch import Command, settled_status
from traderia.mt5.reconcile import (
    Candidate,
    CommentMatch,
    OutstandingBook,
    ReconcileQuery,
    ReconcileResult,
    ReconcileStatus,
)
from traderia.mt5.simulation_settling import UnknownOutcomes
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

UNKNOWN, FILLED, SKEW = CommandStatus.UNKNOWN, CommandStatus.FILLED, timedelta(seconds=5)
OPEN = {CommandStatus.SENDING, UNKNOWN, None}


class Case:
    def __init__(self, *commands: Command, **states: CommandStatus | None) -> None:
        self.commands = {command.command_id: command for command in commands}
        self.states: dict[UUID, CommandStatus | None] = dict.fromkeys(self.commands, states.get("status", UNKNOWN))
        self.audit = AuditTrail()
        self.book = OutstandingBook(self.audit)
        self.settled: list[tuple[UUID, bool]] = []  # la commande, et si le registre bloquait encore
        self.failure: Exception | None = None
        self.written = False
        """Avec ``failure`` : l'écriture a tenu, seule sa confirmation s'est perdue."""

    def settle(self, command: Command, result: ReconcileResult) -> CommandStatus:
        if self.failure is None or self.written:
            self.settled.append((command.command_id, self.book.blocking))
            self.states[command.command_id] = settled_status(result)
        if self.failure is not None:
            raise self.failure
        return settled_status(result)

    def outcomes(self) -> UnknownOutcomes:
        return UnknownOutcomes(
            scope=scope(),
            unsettled=lambda ref: {key: status for key, status in self.states.items() if status in OPEN},
            status=self.states.get,
            command=self.commands.get,
            settle=self.settle,
            broker=make_broker(FixedClock(NOW)),
            outstanding=self.book,
            clock=FixedClock(NOW),
            clock_skew=SKEW,
        )


@pytest.fixture
def answered(monkeypatch: pytest.MonkeyPatch) -> list[ReconcileQuery]:
    """Le courtier prouve l'exécution de tout ce qu'on lui demande."""
    asked: list[ReconcileQuery] = []

    def proven(reader: object, query: ReconcileQuery) -> ReconcileResult:
        asked.append(query)
        return ReconcileResult(ReconcileStatus.FILLED, query, filled_volume=query.volume, final=True)

    monkeypatch.setattr(simulation_settling, "reconcile", proven)
    return asked


def test_nothing_to_settle_is_settled() -> None:
    assert Case().outcomes().run()


@pytest.mark.parametrize("make", [entry, closing, partial_closing])
def test_a_proven_outcome_is_written_before_the_book_lets_go(
    answered: list[ReconcileQuery], make: Callable[[], Command]
) -> None:
    command = make()
    case = Case(command)
    assert case.outcomes().run()
    assert case.settled == [(command.command_id, True)]
    assert not case.book.blocking
    (query,) = answered
    assert (query.comment, query.window_start) == (command.comment, int((command.created_at - SKEW).timestamp()))


def test_a_failed_writing_keeps_the_command_blocking(answered: list[ReconcileQuery]) -> None:
    case = Case(entry())
    case.failure = CommandJournalError("base perdue")
    with pytest.raises(CommandJournalError):
        case.outcomes().run()
    assert case.book.blocking
    case.failure = None
    assert case.outcomes().run()  # la même demande, sans seconde entrée au registre
    assert len(set(answered)) == 1 and not case.book.blocking


@pytest.mark.parametrize("written", [True, False], ids=["written", "lost"])
def test_a_writing_without_confirmation_blocks_then_frees_the_book(
    answered: list[ReconcileQuery], written: bool
) -> None:
    """Écrite, la commande n'est plus « sans issue » au journal : rien d'autre ne la sortirait du registre."""
    command = entry()
    case = Case(command)
    case.failure, case.written = CommandJournalError("sans confirmation"), written
    with pytest.raises(CommandJournalError):
        case.outcomes().run()
    assert case.book.blocking
    case.failure = None
    assert case.outcomes().run()
    assert not case.book.blocking
    assert case.states == {command.command_id: FILLED}
    assert len(case.settled) == 1  # jamais écrite deux fois


PROOFS = ReconcileStatus


@pytest.mark.parametrize(
    ("journal", "broker", "freed"),
    [
        (FILLED, PROOFS.FILLED, True),
        (CommandStatus.FAILED, PROOFS.NOT_EXECUTED, True),
        (FILLED, PROOFS.NO_TRACE, False),
        (FILLED, PROOFS.NOT_EXECUTED, False),
        (FILLED, PROOFS.PARTIALLY_FILLED, False),
        (CommandStatus.FAILED, PROOFS.FILLED, False),
        (CommandStatus.PENDING, PROOFS.FILLED, False),
        (CommandStatus.PENDING, PROOFS.NO_TRACE, False),
        ("absent", PROOFS.FILLED, False),
    ],
)
def test_a_command_no_longer_unknown_leaves_the_book_only_on_two_agreeing_proofs(
    monkeypatch: pytest.MonkeyPatch, journal: CommandStatus | str, broker: ReconcileStatus, freed: bool
) -> None:
    """Le journal relu donne un état définitif **et** le courtier prouve le même ; sinon la commande bloque encore."""
    command = entry()
    case = Case(command)
    assert not case.outcomes().run()  # aucune trace encore : elle entre au registre
    if isinstance(journal, CommandStatus):
        case.states[command.command_id] = journal
    else:
        del case.states[command.command_id]
    monkeypatch.setattr(
        simulation_settling,
        "reconcile",
        lambda reader, query: ReconcileResult(broker, query, filled_volume=query.volume, final=True),
    )
    with capture_logs() as logs:
        assert case.outcomes().run() is freed
    assert case.book.blocking is not freed
    assert case.settled == []  # rien n'est écrit au journal
    told = [(log["event"], log["log_level"]) for log in logs]
    assert told == ([] if freed else [("simulation_settling.proofs_disagree", "critical")])


def test_an_outcome_without_a_trace_is_audited_when_it_changes_not_at_every_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    case = Case(entry())
    seen = [
        (PROOFS.NO_TRACE, ()),
        (PROOFS.NO_TRACE, ()),
        (PROOFS.INCOMPLETE, ("ordre sans transaction",)),
        (PROOFS.INCOMPLETE, ("position sans transaction",)),
        (PROOFS.INCOMPLETE, ("position sans transaction",)),
        (PROOFS.NO_TRACE, ()),
    ]
    left = iter(seen)

    def read(reader: object, query: ReconcileQuery) -> ReconcileResult:
        status, reasons = next(left)
        return ReconcileResult(status, query, reasons=reasons)

    monkeypatch.setattr(simulation_settling, "reconcile", read)
    for _ in seen:
        assert not case.outcomes().run()
    told = [payload for _, action, _, payload in case.audit.events if action.startswith("order.reconciliation.")]
    assert told == [{"status": seen[n][0].value, "reasons": list(seen[n][1])} for n in (0, 2, 3, 5)]
    assert case.book.blocking


def found(*candidates: tuple[int, str]) -> tuple[Candidate, ...]:
    """Des candidats du courtier : un numéro d'ordre et un prix."""
    return tuple(
        Candidate(
            order_ticket=ticket,
            order=cast(BrokerOrder, SimpleNamespace(ticket=ticket, price_open=Decimal(price))),
            deals=(),
            position=None,
            comment_match=CommentMatch.EXACT,
            evidence=(),
            conflicts=(),
            confidence=None,
        )
        for ticket, price in candidates
    )


def test_a_candidate_that_appears_is_recorded_and_another_price_is_not(monkeypatch: pytest.MonkeyPatch) -> None:
    """Une décision du propriétaire ne peut retenir qu'un ordre du dernier résultat consigné."""
    case = Case(entry())
    seen = [
        found((11, "1.10"), (12, "1.10")),
        found((11, "1.11"), (12, "1.12")),
        found((11, "1.11"), (12, "1.12"), (13, "1.12")),
        found((11, "1.13"), (12, "1.13"), (13, "1.13")),
        found((11, "1.13"), (12, "1.13"), (14, "1.13")),
    ]
    left = iter(seen)

    def read(reader: object, query: ReconcileQuery) -> ReconcileResult:
        return ReconcileResult(PROOFS.AMBIGUOUS, query, reasons=("SEVERAL_CANDIDATES",), candidates=next(left))

    monkeypatch.setattr(simulation_settling, "reconcile", read)
    kept = []
    for _ in seen:
        assert not case.outcomes().run()
        (held,) = case.book.entries()
        assert isinstance(held.last, ReconcileResult)
        kept.append(held.last.candidates)
    assert kept == [seen[0], seen[0], seen[2], seen[2], seen[4]]
    assert len([action for _, action, _, _ in case.audit.events if action.startswith("order.reconciliation.")]) == 3
    assert case.book.blocking


def test_without_a_trace_the_command_stays_unknown_and_nothing_is_written() -> None:
    case = Case(entry())
    outcomes = case.outcomes()
    assert not outcomes.run() and not outcomes.run()
    assert case.settled == [] and case.book.blocking


@pytest.mark.parametrize("make", [pending_entry, moving_stop, cancelling])
def test_a_command_that_executes_nothing_itself_is_never_settled_here(
    answered: list[ReconcileQuery], make: Callable[[], Command]
) -> None:
    case = Case(make())
    assert not case.outcomes().run()
    assert (case.settled, answered) == ([], [])


def test_an_unreadable_command_does_not_hide_the_others(answered: list[ReconcileQuery]) -> None:
    known = entry()
    case = Case(known)
    case.states = {uuid7(): UNKNOWN, **case.states}
    assert not case.outcomes().run()
    assert case.settled == [(known.command_id, True)]


@pytest.mark.parametrize("status", [CommandStatus.SENDING, None], ids=["sending", "damaged"])
def test_a_state_that_awaits_a_rebuild_is_left_alone(
    answered: list[ReconcileQuery], status: CommandStatus | None
) -> None:
    case = Case(entry(), status=status)
    assert not case.outcomes().run()
    assert (case.settled, answered) == ([], [])


def test_it_needs_a_simulation_scope() -> None:
    case = Case()
    with pytest.raises(SimulationScopeError):
        UnknownOutcomes(
            scope=object(),  # type: ignore[arg-type]
            unsettled=lambda ref: {},
            status=case.states.get,
            command=case.commands.get,
            settle=case.settle,
            broker=make_broker(FixedClock(NOW)),
            outstanding=case.book,
            clock=FixedClock(NOW),
            clock_skew=SKEW,
        )
