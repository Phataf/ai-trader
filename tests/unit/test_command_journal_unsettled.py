"""Ce que la passerelle lit du journal durable (jalon 1.7.3) : les commandes du compte sans issue certaine, et ce qu'une
erreur d'écriture permet de conclure. Sur un double de base ; PostgreSQL : ``tests/integration/test_pg_gateway.py``."""

from __future__ import annotations

import pytest
from structlog.testing import capture_logs

from tests.command_journal_support import A, JournalBase, journal, lost, refused
from tests.dispatch_support import closing, entry
from traderia.core.contracts.enums import CommandStatus
from traderia.storage.db.command_journal import (
    CommandJournalError,
    CommandJournalIntegrityError,
    CommandMoveRefusedError,
    MoveRefusal,
    nothing_was_written,
)

pytestmark = pytest.mark.unit

S = CommandStatus
DOUBTFUL = {MoveRefusal.LEASE_NOT_HELD, MoveRefusal.LEASE_STALE, MoveRefusal.TRANSITION_REUSED}


def test_only_the_commands_without_a_certain_outcome_are_given() -> None:
    commands = {state: (entry(), closing()) for state in S}
    base = JournalBase({c.command_id: state for state, pair in commands.items() for c in pair})
    base.commands = {c.command_id: c for pair in commands.values() for c in pair}
    expected = {c.command_id: state for state in (S.SENDING, S.UNKNOWN) for c in commands[state]}
    assert journal(base).unsettled(A) == expected


def test_a_damaged_command_is_given_without_a_state() -> None:
    broken, sound = closing(), closing()
    base = JournalBase({broken.command_id: S.FILLED, sound.command_id: S.FILLED})
    base.commands = {broken.command_id: broken, sound.command_id: sound}
    base.damaged = {broken.command_id}
    with capture_logs() as logs:
        assert journal(base).unsettled(A) == {broken.command_id: None}
    assert [log["event"] for log in logs] == ["command_journal.integrity_broken"]


def test_the_journal_of_another_account_is_refused() -> None:
    with pytest.raises(ValueError, match="autre compte"):
        journal(JournalBase({})).unsettled("xm-demo-b")


@pytest.mark.parametrize("refusal", list(MoveRefusal))
def test_what_a_refusal_proves(refusal: MoveRefusal) -> None:
    """Un bail perdu peut suivre une première tentative dont l'écriture a tenu : il ne prouve rien. Un identifiant déjà
    servi est un défaut : il ne prouve rien non plus."""
    assert nothing_was_written(CommandMoveRefusedError(refusal)) is (refusal not in DOUBTFUL)


@pytest.mark.parametrize(
    "error",
    [CommandJournalError("x"), CommandJournalIntegrityError("x"), lost(), refused(MoveRefusal.EXPIRED), OSError()],
)
def test_any_other_error_proves_nothing(error: Exception) -> None:
    assert not nothing_was_written(error)
