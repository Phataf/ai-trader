"""Faits tirés du journal durable des commandes (ADR 0044, racine ``traderia.runtime``) :

- ``JournalEntriesReader`` : les entrées signées d'un compte, avec leur issue certaine ou non ; une lecture impossible
  est ``None``, jamais « aucune entrée », donc refuse toute entrée nouvelle ;
- ``CommandOutcomeReader`` : l'état d'une commande de sortie, lu par le suivi des sorties et par leur signataire.

Rien ici n'est branché sur ``ControlFactsReader`` : ce raccord vient avec la composition du service.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from pathlib import Path
from typing import cast
from uuid import UUID, uuid4

import pytest
from sqlalchemy import Connection
from structlog.testing import capture_logs

from tests.command_journal_support import SETTINGS, A
from tests.factories import NOW
from traderia.control.exits import CommandReading
from traderia.control_service.unsettled import SignedEntry
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import FixedClock
from traderia.mt5.dispatch import TRANSITIONS
from traderia.runtime import command_journal as module
from traderia.runtime.command_journal import CommandOutcomeReader, JournalEntriesReader
from traderia.storage.db.command_journal import CommandJournalError, CommandJournalIntegrityError, CommandState

S = CommandStatus
AS_OF = NOW + timedelta(seconds=10)
EXPIRY = NOW + timedelta(seconds=30)
PERIOD = timedelta(seconds=SETTINGS.expiry_sweep_period_seconds)


def state(
    status: CommandStatus,
    *,
    kind: str = "order",
    at: datetime | None = None,
    created: datetime = NOW,
    expires: datetime = EXPIRY,
    reason: str | None = "motif",
) -> CommandState:
    pending = status is S.PENDING
    return CommandState(
        command_id=uuid4(),
        kind=kind,
        account_ref=A,
        created_at=created,
        expires_at=expires,
        seq=0 if pending else 2,
        status=status,
        reason=None if pending else reason,
        noted_at=None if pending else at or NOW + timedelta(seconds=1),
        clock_stepped_back=False,
    )


class States:
    """Double de ``PgCommandStates``."""

    def __init__(self, *states: CommandState, error: Exception | None = None) -> None:
        self.states, self.error, self.asked = states, error, list[str]()
        self.reads: list[tuple[frozenset[UUID], Connection | None]] = []

    def entries(self, account_ref: str) -> tuple[CommandState, ...]:
        self.asked.append(account_ref)
        if self.error is not None:
            raise self.error
        return tuple(s for s in self.states if s.kind == "order")

    def states_of(
        self, command_ids: Iterable[UUID], *, connection: Connection | None = None
    ) -> Mapping[UUID, CommandState]:
        wanted = set(command_ids)
        self.reads.append((frozenset(wanted), connection))
        if self.error is not None:
            raise self.error
        return {s.command_id: s for s in self.states if s.command_id in wanted}


def entries(*states: CommandState, now: datetime = AS_OF) -> JournalEntriesReader:
    return JournalEntriesReader(States(*states), clock=FixedClock(now))


# --- entrées sans issue -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", list(S))
def test_an_entry_is_settled_only_by_a_final_state(status: CommandStatus) -> None:
    """« Définitif » a une seule définition, celle des transitions de la passerelle."""
    one = state(status)
    found = entries(one).read(A, as_of=AS_OF)
    assert found is not None
    settled = one.noted_at if status not in TRANSITIONS else None
    assert found.signed == (SignedEntry(command_id=one.command_id, settled_at=settled),)


def test_the_fact_keeps_what_was_not_settled_at_the_start_of_the_reading() -> None:
    before = state(S.FILLED, at=AS_OF - timedelta(microseconds=1))
    same = state(S.FILLED, at=AS_OF)
    after = state(S.REJECTED, at=AS_OF + timedelta(seconds=1))
    unknown, waiting = state(S.UNKNOWN), state(S.PENDING)
    reader = entries(before, same, after, unknown, waiting, now=AS_OF + timedelta(seconds=2))
    fact = reader.unsettled_entries(A, as_of=AS_OF)
    assert fact is not None
    assert set(fact.command_ids) == {same.command_id, after.command_id, unknown.command_id, waiting.command_id}
    assert (fact.as_of, fact.read_at) == (AS_OF, AS_OF + timedelta(seconds=2))


def test_an_entry_overdue_and_never_sent_still_blocks_and_is_named_apart() -> None:
    overdue, waiting, unknown = state(S.PENDING, expires=AS_OF), state(S.PENDING), state(S.UNKNOWN)
    reader = entries(overdue, waiting, unknown)
    found = reader.read(A, as_of=AS_OF)
    assert found is not None
    assert found.never_sent == (overdue.command_id,)
    fact = reader.unsettled_entries(A, as_of=AS_OF)
    assert fact is not None
    assert overdue.command_id in fact.command_ids  # échec fermé : le balayage la lève, jamais la lecture


def test_unsettled_entries_are_told_with_their_state_and_their_age() -> None:
    old = state(S.UNKNOWN, created=NOW - timedelta(seconds=50))
    young = state(S.PENDING)
    with capture_logs() as logs:
        entries(old, young, state(S.FILLED)).unsettled_entries(A, as_of=AS_OF)
    (log,) = [log for log in logs if log["event"] == "runtime.entries_unsettled"]
    assert (log["log_level"], log["account_ref"], log["oldest_seconds"]) == ("warning", A, 60)
    assert log["entries"] == [
        {"command_id": str(old.command_id), "status": "UNKNOWN", "age_seconds": 60},
        {"command_id": str(young.command_id), "status": "PENDING", "age_seconds": 10},
    ]
    assert log["never_sent"] == []


def test_nothing_unsettled_says_nothing_and_gives_an_empty_fact() -> None:
    with capture_logs() as logs:
        fact = entries(state(S.FILLED)).unsettled_entries(A, as_of=AS_OF)
    assert fact is not None
    assert fact.command_ids == ()
    assert logs == []


@pytest.mark.parametrize("error", [CommandJournalError("base"), CommandJournalIntegrityError("trou")])
def test_an_uncertain_journal_gives_no_fact_so_every_new_entry_is_refused(error: Exception) -> None:
    reader = JournalEntriesReader(States(error=error), clock=FixedClock(AS_OF))
    with capture_logs() as logs:
        assert reader.unsettled_entries(A, as_of=AS_OF) is None
        assert reader.read(A, as_of=AS_OF) is None
    assert {log["event"] for log in logs} == {"runtime.journal_read_failed"}
    assert all(log["error"] == type(error).__name__ and log["account_ref"] == A for log in logs)


def test_an_error_that_is_not_a_reading_error_is_not_swallowed() -> None:
    reader = JournalEntriesReader(States(error=KeyError("défaut")), clock=FixedClock(AS_OF))
    with pytest.raises(KeyError):
        reader.unsettled_entries(A, as_of=AS_OF)


def test_the_final_states_are_not_copied_here() -> None:
    """La règle « définitif » vient de ``TRANSITIONS`` : aucun état de commande n'est nommé par le module, hors de
    ``PENDING``, l'absence de tout passage."""
    tree = ast.parse(Path(str(module.__file__)).read_text(encoding="utf-8"))
    named = {
        node.attr
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "CommandStatus"
    }
    assert named <= {"PENDING"}


# --- issue d'une sortie -----------------------------------------------------------------------------------------------


def outcomes(*states: CommandState, now: datetime = AS_OF, error: Exception | None = None) -> CommandOutcomeReader:
    return CommandOutcomeReader(States(*states, error=error), clock=FixedClock(now), sweep_period=PERIOD)


@pytest.mark.parametrize("status", [s for s in S if s is not S.PENDING])
def test_an_outcome_carries_its_state_its_instant_and_its_reason(status: CommandStatus) -> None:
    close = state(status, kind="management", at=NOW + timedelta(seconds=4), reason="refus du courtier")
    assert outcomes(close)(close.command_id) == CommandReading(
        status=status, at=NOW + timedelta(seconds=4), reason="refus du courtier"
    )


def test_a_command_never_picked_up_reads_as_pending_since_its_creation() -> None:
    close = state(S.PENDING, kind="management")
    assert outcomes(close)(close.command_id) == CommandReading(status=S.PENDING, at=NOW, reason="")


def test_a_command_the_base_does_not_know_has_no_reading() -> None:
    assert outcomes()(uuid4()) is None


@pytest.mark.parametrize("error", [CommandJournalError("base"), CommandJournalIntegrityError("trou")])
def test_an_unreadable_outcome_raises_and_is_never_pending(error: Exception) -> None:
    with pytest.raises(CommandJournalError):
        outcomes(error=error)(uuid4())


def test_several_outcomes_are_read_at_once_on_the_connection_of_the_caller() -> None:
    """Le signataire relit toutes les fermetures d'un ticket sous le verrou de ce ticket. Une lecture par fermeture
    serait lente ; une seconde connexion du même groupe pourrait attendre la première sans fin."""
    first, second, stranger = state(S.REJECTED, kind="management"), state(S.UNKNOWN, kind="management"), uuid4()
    double = States(first, second)
    read = CommandOutcomeReader(double, clock=FixedClock(AS_OF), sweep_period=PERIOD)
    held = cast(Connection, object())
    found = read.many((first.command_id, second.command_id, stranger), connection=held)
    assert {cid: reading.status for cid, reading in found.items()} == {
        first.command_id: S.REJECTED,
        second.command_id: S.UNKNOWN,
    }
    assert double.reads == [(frozenset({first.command_id, second.command_id, stranger}), held)]


@pytest.mark.parametrize(("late", "alerts"), [(PERIOD, 0), (PERIOD + timedelta(microseconds=1), 1)])
def test_an_exit_never_swept_is_critical_even_when_the_connector_is_silent(late: timedelta, alerts: int) -> None:
    """Le signataire attend ``EXPIRED`` pour remplacer une fermeture. Si le connecteur ne balaie plus, c'est ici, du
    côté du contrôle, que la sortie retenue se dit."""
    close, order = state(S.PENDING, kind="management"), state(S.PENDING)
    read = outcomes(close, order, now=EXPIRY + late)
    with capture_logs() as logs:
        assert read(close.command_id) is not None
        assert read(order.command_id) is not None
    found = [log for log in logs if log["event"] == "runtime.exit_expiry_unwritten"]
    assert len(found) == alerts
    assert all((log["log_level"], log["command_id"]) == ("critical", str(close.command_id)) for log in found)
