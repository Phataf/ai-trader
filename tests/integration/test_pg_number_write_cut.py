"""La liaison coupée par le serveur pendant l'écriture du numéro d'ordre d'une entrée (ADR 0048, amendement 2, partie
A) : ce que seule la base prouve. Bases jetables, données fictives.

La coupure tombe après ``tia.move_command`` et avant la ligne du numéro, dans la même transaction. Le même cas sans
base, et sa suite dans le service simulé : ``tests/unit/test_number_write_cut.py``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import pytest
from sqlalchemy import event

from tests.command_journal_support import SETTINGS
from tests.integration.test_pg_command_journal import terminate
from tests.integration.test_pg_signed_entries import SENT_ONLY, SETTLED, S, outcome, report, sending
from tests.pg_support import PgTestDatabase
from traderia.core.contracts import OrderCommand
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.integration

type Kept = tuple[list[tuple[int, str]], list[int | None]]


@dataclass
class Seen:
    """``cuts`` : ce qui était en base à chaque coupure. ``writes`` : combien de fois le numéro a voulu s'écrire."""

    cuts: list[Kept] = field(default_factory=list)
    writes: int = 0


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def account() -> str:
    return f"sim-{uuid.uuid4().hex[:12]}"


@contextmanager
def cutting(db: PgTestDatabase, command: OrderCommand, cuts: int) -> Iterator[Seen]:
    """Le serveur ferme la liaison au moment où le numéro s'écrit, ``cuts`` fois. Le reste d'une tentative précédente
    se verrait à la suivante."""
    engine = db.as_role("tia_exec")
    seen = Seen()

    def cut(connection: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if "INSERT INTO tia.execution_reports" not in statement:
            return
        seen.writes += 1
        if len(seen.cuts) < cuts:
            seen.cuts.append(outcome(db, command))
            terminate(db, connection.connection.dbapi_connection.info.backend_pid)

    event.listen(engine, "before_cursor_execute", cut)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", cut)


@pytest.mark.parametrize("cuts", [1, 2])
def test_a_link_cut_while_the_number_is_written_leaves_neither_then_both_once(
    db: PgTestDatabase, account: str, cuts: int
) -> None:
    the_journal, command = sending(db, account)
    with cutting(db, command, cuts) as seen:
        assert the_journal.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command, 121))
    assert (seen.cuts, seen.writes) == ([(SENT_ONLY, [])] * cuts, cuts + 1)
    assert outcome(db, command) == (SETTLED, [121])


def test_a_link_cut_at_every_attempt_writes_neither_then_both_come_at_the_return(
    db: PgTestDatabase, account: str
) -> None:
    the_journal, command = sending(db, account)
    attempts = SETTINGS.move_attempts
    with cutting(db, command, attempts) as seen, pytest.raises(CommandJournalError, match="sans confirmation"):
        the_journal.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command, 122))
    assert (seen.cuts, seen.writes) == ([(SENT_ONLY, [])] * attempts, attempts)
    assert outcome(db, command) == (SENT_ONLY, [])
    assert the_journal.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command, 122))
    assert outcome(db, command) == (SETTLED, [122])
