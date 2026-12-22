"""Contrôle d'entrée du service simulé : tout ce qu'``EntryGate`` retient, sauf le gardien, que la simulation n'a pas.

Il ne se construit qu'avec une portée ouverte. Le mandat et la demande d'arrêt se relisent à chaque appel, donc juste
avant l'envoi : une entrée déjà signée ne part plus si l'un des deux a changé. Le second groupe passe par la vraie
passerelle et le vrai répartiteur, avec un courtier factice.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from typing import Any, cast

import pytest

from tests.dispatch_support import closing, entry
from tests.factories import NOW
from tests.fake_broker_support import COMMENT, FX, START_SERVER_S
from tests.gateway_support import A, Desk, MemoryJournal, desk
from tests.mt5_support import AuditTrail
from tests.simulation_support import SESSION, scope, session_mandate
from traderia.control.simulation import SimulationScope, SimulationScopeError
from traderia.core.contracts import Mandate
from traderia.core.contracts.enums import CommandStatus, KillSwitchLevel
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.mt5.entry_gate import EntryGate
from traderia.mt5.reconcile import OutstandingBook, ReconcileQuery
from traderia.mt5.simulation_gate import SimulationEntryGate

pytestmark = pytest.mark.unit

S = CommandStatus


class Bench:
    def __init__(self) -> None:
        self.clock = FixedClock(NOW)
        self.book = OutstandingBook(AuditTrail())
        self.mandate: Mandate | type[Exception] | None = session_mandate()
        self.stop: bool | type[Exception] = False

    def read_mandate(self) -> Mandate | None:
        if isinstance(self.mandate, type):
            raise self.mandate("lecture impossible")
        return self.mandate

    def read_stop(self) -> bool:
        if isinstance(self.stop, type):
            raise self.stop("lecture impossible")
        return self.stop

    def gate(self, **over: Any) -> SimulationEntryGate:
        parts: dict[str, Any] = {
            "scope": scope(),
            "mandate": self.read_mandate,
            "stop_requested": self.read_stop,
            "outstanding": self.book,
            "clock": self.clock,
        }
        parts.update(over)
        return SimulationEntryGate(**parts)

    def lose_an_outcome(self) -> None:
        query = ReconcileQuery(
            comment=COMMENT,
            magic=101,
            symbol=FX,
            volume=Decimal("0.01"),
            window_start=START_SERVER_S,
            window_end=START_SERVER_S + 60,
        )
        self.book.open(uuid7(), query, opened_at=NOW, stop_move_of=None)


def test_a_running_session_leaves_no_doubt() -> None:
    assert Bench().gate()(SESSION) == ()


@pytest.mark.parametrize("wrong", [None, True, "sim-s01", object()])
def test_nothing_but_an_open_scope_builds_the_gate(wrong: object) -> None:
    with pytest.raises(SimulationScopeError, match="aucune portée"):
        Bench().gate(scope=wrong)


def test_the_gate_of_the_terminal_accepts_no_scope() -> None:
    """Aucun réglage n'ôte le gardien d'``EntryGate`` : l'exception vit dans une autre classe."""
    with pytest.raises(TypeError, match="scope"):
        cast(Any, EntryGate)(scope=scope())


def test_another_account_is_refused() -> None:
    assert Bench().gate()("sim-s02") == ("compte autre que celui de la session",)
    assert Bench().gate()(A) == ("compte autre que celui de la session",)


def outcome_unknown(b: Bench) -> None:
    b.lose_an_outcome()


def mandate_expired(b: Bench) -> None:
    assert isinstance(b.mandate, Mandate)
    b.clock.advance(int((b.mandate.valid_until - NOW).total_seconds()))


def mandate_not_yet_valid(b: Bench) -> None:
    b.mandate = session_mandate(valid_from=NOW + timedelta(seconds=1))


def mandate_gone(b: Bench) -> None:
    b.mandate = None


def mandate_unreadable(b: Bench) -> None:
    b.mandate = OSError


def mandate_of_another_session(b: Bench) -> None:
    b.mandate = session_mandate("sim-s02")


def stop_asked(b: Bench) -> None:
    b.stop = True


def stop_unreadable(b: Bench) -> None:
    b.stop = OSError


@pytest.mark.parametrize(
    ("trouble", "reason"),
    [
        (outcome_unknown, "commande à l'issue inconnue, non résolue"),
        (mandate_expired, "mandat de la session plus en vigueur"),
        (mandate_not_yet_valid, "mandat de la session plus en vigueur"),
        (mandate_gone, "mandat de la session plus en vigueur"),
        (mandate_unreadable, "mandat de la session illisible"),
        (mandate_of_another_session, "mandat d'une autre session"),
        (stop_asked, "arrêt de la session demandé"),
        (stop_unreadable, "demande d'arrêt illisible"),
    ],
)
def test_each_remaining_doubt_holds_an_entry(trouble: Callable[[Bench], None], reason: str) -> None:
    """Le contrôle est construit avant : il relit tout à l'appel."""
    bench = Bench()
    gate = bench.gate()
    assert gate(SESSION) == ()
    trouble(bench)
    assert gate(SESSION) == (reason,)


# --- dans la passerelle et le répartiteur -----------------------------------------------------------------------------


class SessionDesk:
    """La vraie passerelle et le vrai répartiteur du banc, avec le contrôle simulé à la place d'``EntryGate``. Le banc
    nomme son compte ``A`` : la portée est celle de la session, le banc traduit."""

    def __init__(self) -> None:
        self.bench = Bench()
        self.entry, self.exit = entry(), closing()
        self.desk, self.memory = desk(self.entry, self.exit)
        gate = self.bench.gate()
        self.after_signing: Callable[[], None] = lambda: None
        original = Desk._entry_gate

        def read(account_ref: str) -> tuple[str, ...]:
            assert account_ref == A
            original(self.desk, account_ref)
            self.after_signing()
            return gate(SESSION)

        self.desk.gateway._entry_gate = read

    def outcome(self) -> tuple[CommandStatus, int]:
        self.desk.dispatcher.dispatch(self.entry)
        return self.memory.states[self.entry.command_id], self.desk.sends(self.entry)

    def exit_leaves(self) -> bool:
        self.desk.dispatcher.dispatch(self.exit)
        return self.desk.sends(self.exit) == 1


def test_an_entry_of_a_running_session_leaves_once() -> None:
    assert SessionDesk().outcome() == (S.FILLED, 1)


@pytest.mark.parametrize("trouble", [outcome_unknown, mandate_gone, stop_asked])
def test_a_signed_entry_no_longer_leaves_and_the_journal_says_so(trouble: Callable[[Bench], None]) -> None:
    session = SessionDesk()
    trouble(session.bench)
    assert session.outcome() == (S.CANCELLED, 0)
    assert session.exit_leaves()


def test_a_stop_asked_while_the_entry_is_being_prepared_still_holds_it() -> None:
    """Dernière relecture, après ``SENDING`` : rien n'est transmis, et le refus est certain."""
    session = SessionDesk()
    world = session.desk.worlds[session.entry.command_id]
    world.on_prepare = lambda: stop_asked(session.bench)
    assert session.outcome() == (S.REJECTED, 0)


def test_the_gateway_the_book_and_the_emergency_stop_hold_as_before() -> None:
    closed = SessionDesk()
    closed.desk.gateway._entries_open = False
    assert closed.outcome() == (S.CANCELLED, 0)

    book = SessionDesk()
    book.desk.book = False
    assert book.outcome() == (S.CANCELLED, 0)

    for level in (KillSwitchLevel.PAUSE_ENTRIES, KillSwitchLevel.CLOSE_ALL_AND_LOCK, None):
        stopped = SessionDesk()
        next(iter(stopped.desk.worlds.values())).set_stop(level)
        assert stopped.outcome() == (S.CANCELLED, 0)


def test_the_scope_of_the_bench_is_a_real_one() -> None:
    assert type(scope()) is SimulationScope
    assert isinstance(desk(entry())[1], MemoryJournal)
