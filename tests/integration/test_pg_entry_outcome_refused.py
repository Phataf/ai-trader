"""La base refuse l'issue d'une entrée et son numéro d'ordre : ce que seul PostgreSQL prouve. Bases jetables, données
fictives.

Le même cas sans base : ``tests/unit/test_entry_outcome_refused.py``.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import event, text

from tests.command_journal_support import SETTINGS
from tests.integration.pg_command_journal_support import AT, Journal, closed, journal, ordered, written
from tests.integration.test_pg_exit_renewal import cutting
from tests.integration.test_pg_signed_entries import SETTLED, S, numbers, report
from tests.pg_support import PgTestDatabase
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.gateway import AccountGateway
from traderia.storage.db.command_journal import CommandJournalError, nothing_was_written

pytestmark = pytest.mark.integration


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    """Une base par essai : l'un d'eux retire un droit."""
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def account() -> str:
    return f"sim-{uuid.uuid4().hex[:12]}"


def opened(the_journal: Journal, account: str) -> AccountGateway:
    built = AccountGateway(
        the_journal,
        account_ref=account,
        reread=lambda: None,
        book_open=lambda account_ref: True,
        entry_gate=lambda account_ref: (),
        nothing_written=nothing_was_written,
        clock=FixedClock(AT),
        entries=the_journal,
    )
    assert built.rebuild()
    assert built.entries_open
    return built


def numbers_allowed(db: PgTestDatabase, *, allowed: bool) -> None:
    change = "GRANT INSERT ON tia.execution_reports TO" if allowed else "REVOKE INSERT ON tia.execution_reports FROM"
    with db.engine.begin() as admin:
        admin.execute(text(f"{change} tia_exec"))


def test_a_number_refused_by_the_base_holds_no_exit(db: PgTestDatabase, account: str) -> None:
    the_journal, command, exit_ = journal(db, account), ordered(db, account), closed(db, account)
    gateway = opened(the_journal, account)
    gateway.move(command.command_id, S.PENDING, S.SENDING, "envoi")
    numbers_allowed(db, allowed=False)
    with pytest.raises(CommandJournalError, match="refusée par la base"):
        gateway.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command, 131))
    assert (gateway.exits_open, gateway.entries_open) == (True, False)
    assert (written(db, command), numbers(db, command)) == ([(1, "SENDING"), (2, "UNKNOWN")], [])
    gateway.move(exit_.command_id, S.PENDING, S.SENDING, "envoi")  # sans aucune reconstruction
    gateway.move(exit_.command_id, S.SENDING, S.FILLED, "fermée")
    assert written(db, exit_) == [(1, "SENDING"), (2, "FILLED")]
    assert not gateway.open_entries()
    numbers_allowed(db, allowed=True)
    assert gateway.move_entry(command.command_id, S.UNKNOWN, S.SENT, "relu", report(command, 131))
    assert gateway.open_entries()
    assert numbers(db, command) == [131]


def test_an_outcome_kept_without_an_answer_is_never_replaced(db: PgTestDatabase, account: str) -> None:
    """La base a tout écrit, et chaque réponse se perd : elle refuse ensuite ``UNKNOWN``, et tout se ferme."""
    the_journal, command = journal(db, account), ordered(db, account)
    gateway = opened(the_journal, account)
    gateway.move(command.command_id, S.PENDING, S.SENDING, "envoi")
    engine, cut = db.as_role("tia_exec"), cutting(db, SETTINGS.move_attempts, after_commit=True)
    event.listen(engine, "commit", cut)
    try:
        with pytest.raises(CommandJournalError, match="sans confirmation"):
            gateway.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command, 132))
    finally:
        event.remove(engine, "commit", cut)
    assert (gateway.exits_open, gateway.entries_open) == (False, False)
    assert (written(db, command), numbers(db, command)) == (SETTLED, [132])
    assert gateway.rebuild()
    assert (gateway.exits_open, gateway.entries_open) == (True, True)
