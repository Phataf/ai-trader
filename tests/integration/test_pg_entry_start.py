"""Ce que le compte portait avant l'envoi, dans la ligne ``SENDING`` (colonne de la migration 0018)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import event, text

from tests.integration.pg_command_journal_support import closed, journal, lease, ordered, rows
from tests.pg_support import PgTestDatabase
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ids import uuid7
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db.command_journal import CommandMoveRefusedError, MoveRefusal

pytestmark = pytest.mark.integration

S = CommandStatus


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def account() -> str:
    return f"sim-{uuid.uuid4().hex[:12]}"


@pytest.mark.parametrize("numbers", [frozenset({5, 12, 11}), frozenset[int]()], ids=["trois-numeros", "compte-vide"])
def test_the_list_is_in_the_line_that_says_sending(db: PgTestDatabase, account: str, numbers: frozenset[int]) -> None:
    the_journal, order = journal(db, account), ordered(db, account)
    the_journal.start_entry(order.command_id, "appel", numbers)
    [line] = rows(db, order)
    assert (line.before_status, line.after_status, line.tickets_before) == ("PENDING", "SENDING", sorted(numbers))
    the_journal.move(order.command_id, S.SENDING, S.UNKNOWN, "réponse perdue")
    assert the_journal.numbers_before([order.command_id]) == {order.command_id: numbers}


def test_a_line_without_a_list_is_never_read_as_an_empty_one(db: PgTestDatabase, account: str) -> None:
    the_journal, close = journal(db, account), closed(db, account)
    the_journal.through(close, S.SENDING)
    assert the_journal.numbers_before([close.command_id, uuid7()]) == {close.command_id: None}


def test_a_command_that_never_left_has_no_line(db: PgTestDatabase, account: str) -> None:
    the_journal, order = journal(db, account), ordered(db, account)
    the_journal.through(order, S.REJECTED)
    assert the_journal.numbers_before([order.command_id]) == {}


def test_a_refused_start_writes_neither_the_state_nor_the_list(db: PgTestDatabase, account: str) -> None:
    the_journal, first, second = journal(db, account), ordered(db, account), ordered(db, account)
    the_journal.start_entry(first.command_id, "appel", frozenset())
    with pytest.raises(CommandMoveRefusedError) as refused:
        the_journal.start_entry(second.command_id, "appel", frozenset({5}))
    assert refused.value.refusal is MoveRefusal.JOURNAL_UNCERTAIN
    assert rows(db, second) == []


def test_a_connection_cut_while_committing_keeps_one_line_with_its_list(db: PgTestDatabase, account: str) -> None:
    held, order = lease(db, account), ordered(db, account)
    engine = db.as_role("tia_exec")
    cuts: list[int] = []

    def cut(connection: Any) -> None:
        if not cuts:
            cuts.append(connection.connection.dbapi_connection.info.backend_pid)
            with db.engine.begin() as admin:
                admin.execute(text("SELECT pg_terminate_backend(:p)"), {"p": cuts[0]})

    event.listen(engine, "commit", cut)
    try:
        journal(db, account, held=held).start_entry(order.command_id, "appel", frozenset({5}))
    finally:
        event.remove(engine, "commit", cut)
    assert len(cuts) == 1
    assert [(line.after_status, line.tickets_before) for line in rows(db, order)] == [("SENDING", [5])]
