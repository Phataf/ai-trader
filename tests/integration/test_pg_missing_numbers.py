"""Le numéro d'ordre retrouvé après coup, sur un vrai serveur. CI seulement.

- **La liste** : les entrées parties ou exécutées, sans aucun numéro écrit, de ce compte seulement.
- **L'écriture** : sous le bail, jamais un numéro d'une autre entrée, jamais par un programme remplacé.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest

from tests.integration.pg_command_journal_support import age_heartbeat, closed, journal, lease, ordered, written
from tests.integration.test_pg_signed_entries import numbers, report
from tests.pg_support import PgTestDatabase
from traderia.core.contracts.enums import CommandStatus
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.integration

S = CommandStatus


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def account() -> str:
    return f"sim-{uuid.uuid4().hex[:12]}"


def test_only_executed_entries_without_a_number_are_listed(db: PgTestDatabase, account: str) -> None:
    the_journal = journal(db, account)
    expected: dict[uuid.UUID, CommandStatus] = {}
    for last in (S.SENT, S.FILLED, S.PARTIALLY_FILLED, S.REJECTED):
        command = ordered(db, account)
        the_journal.through(command, S.SENDING, last)
        if last in (S.SENT, S.FILLED, S.PARTIALLY_FILLED):
            expected[command.command_id] = last
    ordered(db, account)  # jamais partie
    numbered = ordered(db, account)
    the_journal.through(numbered, S.SENDING)
    assert the_journal.move_entry(numbered.command_id, S.SENDING, S.SENT, "courtier", report(numbered, 71))
    the_journal.through(closed(db, account), S.SENDING, S.FILLED)  # une sortie n'a aucun numéro à garder
    the_journal.through(ordered(db, account), S.SENDING, S.UNKNOWN)  # la dernière : elle retient toute autre entrée
    other = f"{account}-b"
    journal(db, other).through(ordered(db, other), S.SENDING, S.FILLED)
    found = the_journal.executed_without_number()
    assert {one.command.command_id: one.status for one in found} == expected


def test_a_number_found_later_changes_no_outcome(db: PgTestDatabase, account: str) -> None:
    the_journal, command = journal(db, account), ordered(db, account)
    the_journal.through(command, S.SENDING, S.SENT)
    before = written(db, command)
    assert the_journal.attach_number(report(command, 81))
    assert (numbers(db, command), written(db, command)) == ([81], before)
    assert the_journal.executed_without_number() == ()


def test_a_number_of_another_entry_is_refused(db: PgTestDatabase, account: str) -> None:
    the_journal = journal(db, account)
    first, second = ordered(db, account), ordered(db, account)
    for command in (first, second):
        the_journal.through(command, S.SENDING, S.SENT)
    assert the_journal.attach_number(report(first, 91))
    assert not the_journal.attach_number(report(second, 91))
    assert numbers(db, second) == []
    assert [one.command.command_id for one in the_journal.executed_without_number()] == [second.command_id]


def test_a_replaced_program_writes_no_number(db: PgTestDatabase, account: str) -> None:
    held = lease(db, account)
    the_journal, command = journal(db, account, held=held), ordered(db, account)
    the_journal.through(command, S.SENDING, S.SENT)
    age_heartbeat(db, account)
    successor = journal(db, account)
    with pytest.raises(CommandJournalError):
        the_journal.attach_number(report(command, 101))
    assert not held.excluded()  # après une attente trop longue, la base rend le même code
    assert numbers(db, command) == []
    assert successor.attach_number(report(command, 101))


def test_a_report_of_another_account_is_refused(db: PgTestDatabase, account: str) -> None:
    other = f"{account}-b"
    command = ordered(db, other)
    with pytest.raises(ValueError, match="autre compte"):
        journal(db, account).attach_number(report(command, 111))
