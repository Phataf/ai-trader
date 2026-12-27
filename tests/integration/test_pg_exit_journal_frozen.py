"""Carnet des sorties : un programme figé juste après son écriture ne retient la fermeture de personne (ADR 0056)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, event, text

from tests.exit_store_contract import opened
from tests.pg_support import PgTestDatabase
from traderia.control.exit_book import ExitStoreError
from traderia.control.exit_store_pg import PgExitDutyStore
from traderia.core.provenance import EnvironmentKind

pytestmark = pytest.mark.integration

BRIEF = timedelta(milliseconds=200)


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@contextmanager
def after_each_append(engine: Engine, act: Callable[[], None]) -> Iterator[None]:
    """``act`` a lieu quand la base a répondu, avant que le programme reprenne la main : il est figé là."""

    def answered(connection: Any, cursor: Any, statement: str, *rest: Any) -> None:
        if "tia.exit_journal_append" in statement:
            act()

    event.listen(engine, "after_cursor_execute", answered)
    try:
        yield
    finally:
        event.remove(engine, "after_cursor_execute", answered)


def test_a_program_frozen_right_after_its_write_holds_no_other_close(db: PgTestDatabase) -> None:
    frozen = db.as_role("tia_control")
    other = PgExitDutyStore(db.engine, lock_timeout=BRIEF)  # une autre connexion, qui n'attend presque pas
    numbers: list[int] = []
    with after_each_append(frozen, lambda: numbers.append(other.append(opened(8)))):
        first = PgExitDutyStore(frozen).append(opened(7))
    assert (first, numbers) == (1, [2])
    assert [number for number, _ in other.read_after(0)] == [1, 2]


def test_an_answer_lost_after_the_write_is_written_once(db: PgTestDatabase) -> None:
    engine, due = db.as_role("tia_control"), opened(7)

    def lose() -> None:
        raise ConnectionError("réponse perdue")

    store = PgExitDutyStore(engine)
    with after_each_append(engine, lose), pytest.raises(ConnectionError):
        store.append(due)
    assert store.append(due) == 1 and store.events() == (due,)


def test_the_wait_is_bounded_for_that_write_only(db: PgTestDatabase) -> None:
    engine = db.as_role("tia_control")
    shown = text("SELECT current_setting('lock_timeout')")
    with engine.connect() as connection:
        before = connection.execute(shown).scalar_one()
    store = PgExitDutyStore(engine, lock_timeout=BRIEF)
    with db.engine.begin() as holder:
        holder.execute(text("SELECT last_seq FROM tia.exit_journal_head FOR UPDATE"))
        with pytest.raises(ExitStoreError):
            store.append(opened(7))
    assert store.append(opened(7)) == 1
    with engine.connect() as connection:
        assert connection.execute(shown).scalar_one() == before
