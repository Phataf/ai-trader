"""Exit journal on PostgreSQL (1.7.3, S4, plan v1.2 P1-P9): continuity, completeness, identity, idempotence, rights.

What the database must prove, and the memory double could not:

- **continuity**: numbers are given under the head row lock, in the insert transaction; concurrent writers on
  separate connections get 1..N with no hole and no duplicate, and a rolled-back write leaves no hole;
- **completeness**: a read-back is one repeatable-read transaction that reads the head and every row, and refuses a
  truncated tail, a hole, or an unreadable event (``ExitStoreError``);
- **identity**: each row carries its account in a column; a row whose column differs from its event is refused;
- **idempotence**: a write is keyed by its ``event_id``; writing it again gives the same number and no second row,
  and the same ``event_id`` with another content is refused;
- **rights**: ``tia_control`` writes through the journal's function only, ``tia_exec`` reads and cannot write;
- **bounded wait, not a bounded lock duration**: ``lock_timeout`` makes a write that waits for a lock taken elsewhere
  fail in bounded time. Nothing here bounds how long that someone else keeps it.

Rows are damaged by the administrator with triggers bypassed (``session_replication_role``), as a tampering would be.
Synthetic data only, on throwaway databases (CI). A result proves the SQL against PostgreSQL 16, nothing more.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from tests.exit_store_contract import ExitStoreContract, journal, opened
from tests.pg_support import PgTestDatabase
from traderia.control.exit_book import ExitBook, ExitDutyStore, ExitStoreError, ReasonAdded
from traderia.control.exit_store_pg import PgExitDutyStore
from traderia.core.contracts.enums import ManagementReason
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db import migrate

pytestmark = pytest.mark.integration

A = "xm-demo-a"


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


def store_of(db: PgTestDatabase, **timeouts: timedelta) -> PgExitDutyStore:
    return PgExitDutyStore(db.as_role("tia_control"), **timeouts)


def tamper(db: PgTestDatabase, sql: str) -> None:
    with db.engine.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        connection.execute(text(sql))


# --- P1: the common contract ------------------------------------------------------------------------------------------


class TestPgExitDutyStore(ExitStoreContract):
    @pytest.fixture(autouse=True)
    def _database(self, db: PgTestDatabase) -> None:
        self.db = db

    def make_store(self) -> ExitDutyStore:
        return store_of(self.db)


# --- P2, P3: continuity -----------------------------------------------------------------------------------------------


def test_concurrent_writers_get_one_to_n_without_hole_and_the_book_reads_in_that_order(db: PgTestDatabase) -> None:
    writers, each = 6, 10
    numbers: list[int] = []
    guard = threading.Lock()
    errors: list[BaseException] = []

    def write(ticket: int) -> None:
        store = store_of(db)
        try:
            for _ in range(each):
                number = store.append(opened(ticket))
                with guard:
                    numbers.append(number)
        except BaseException as error:
            errors.append(error)

    threads = [threading.Thread(target=write, args=(100 + i,)) for i in range(writers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert errors == []
    assert sorted(numbers) == list(range(1, writers * each + 1))
    rows = store_of(db).read_after(0)
    assert [n for n, _ in rows] == list(range(1, writers * each + 1))
    book = ExitBook.load(store_of(db))
    assert book.last_read == writers * each


def test_a_rolled_back_write_leaves_no_hole(db: PgTestDatabase) -> None:
    store = store_of(db)
    assert store.append(opened(7)) == 1
    with db.as_role("tia_control").connect() as connection:
        transaction = connection.begin()
        connection.execute(
            text("SELECT tia.exit_journal_append(:event_id, :account, :kind, CAST(:body AS jsonb))"),
            {"event_id": uuid4(), "account": A, "kind": "ExitOpened", "body": "{}"},
        )
        transaction.rollback()
    assert store.append(opened(8)) == 2
    assert [n for n, _ in store.read_after(0)] == [1, 2]


# --- P4, P6: completeness and identity on read-back -------------------------------------------------------------------


@pytest.mark.parametrize(
    "damage",
    [
        "DELETE FROM tia.exit_journal WHERE seq = 4",
        "DELETE FROM tia.exit_journal WHERE seq = 2",
        "UPDATE tia.exit_journal SET account_ref = 'xm-demo-b' WHERE seq = 3",
        """UPDATE tia.exit_journal SET body = CAST('{"position_ticket": "x"}' AS jsonb) WHERE seq = 1""",
    ],
    ids=["truncated-tail", "hole", "account-column", "unreadable-event"],
)
def test_a_damaged_journal_is_refused_on_read_back(db: PgTestDatabase, damage: str) -> None:
    store = store_of(db)
    for event in journal():
        store.append(event)
    tamper(db, damage)
    with pytest.raises(ExitStoreError):
        store.read_after(0)
    with pytest.raises(ExitStoreError):
        store.events()


def test_the_head_and_the_rows_agree_after_ordinary_writes(db: PgTestDatabase) -> None:
    store = store_of(db)
    for event in journal():
        store.append(event)
    with db.engine.connect() as connection:
        head = connection.execute(text("SELECT last_seq FROM tia.exit_journal_head")).scalar_one()
        count = connection.execute(text("SELECT count(*) FROM tia.exit_journal")).scalar_one()
    assert head == count == 4


# --- P5: idempotence across processes ---------------------------------------------------------------------------------


def test_a_committed_write_replayed_by_a_new_process_gives_the_same_number(db: PgTestDatabase) -> None:
    event = opened(7)
    assert store_of(db).append(event) == 1
    assert store_of(db).append(event) == 1
    assert store_of(db).events() == (event,)
    other = ReasonAdded(
        account_ref=A, position_ticket=7, reason=ManagementReason.HOLDING_RULE, at=event.at, event_id=event.event_id
    )
    with pytest.raises(ExitStoreError):
        store_of(db).append(other)
    with db.engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM tia.exit_journal")).scalar_one() == 1


# --- P7: rights -------------------------------------------------------------------------------------------------------


def test_the_executor_reads_and_cannot_write(db: PgTestDatabase) -> None:
    store_of(db).append(opened(7))
    executor = db.as_role("tia_exec")
    assert len(PgExitDutyStore(executor).read_after(0)) == 1
    with pytest.raises(ExitStoreError):
        PgExitDutyStore(executor).append(opened(8))
    for sql in (
        "INSERT INTO tia.exit_journal (seq, event_id, account_ref, kind, body) "
        "VALUES (2, gen_random_uuid(), 'a', 'k', '{}')",
        "UPDATE tia.exit_journal_head SET last_seq = 0",
    ):
        with pytest.raises(DBAPIError, match="permission denied"), executor.begin() as connection:
            connection.execute(text(sql))


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE tia.exit_journal SET account_ref = 'xm-demo-b'",
        "DELETE FROM tia.exit_journal",
        "TRUNCATE tia.exit_journal",
        "UPDATE tia.exit_journal_head SET last_seq = 0",
        "INSERT INTO tia.exit_journal (seq, event_id, account_ref, kind, body) "
        "VALUES (9, gen_random_uuid(), 'a', 'k', '{}')",
    ],
    ids=["update", "delete", "truncate", "head", "direct-insert"],
)
def test_the_controller_writes_only_through_the_function(db: PgTestDatabase, sql: str) -> None:
    store_of(db).append(opened(7))
    with pytest.raises(DBAPIError), db.as_role("tia_control").begin() as connection:
        connection.execute(text(sql))
    assert len(store_of(db).read_after(0)) == 1


# --- P8: a bounded wait, not a bounded lock duration ---------------------------------------------------------------


def test_a_write_waiting_for_a_lock_taken_elsewhere_gives_up_after_a_bounded_wait(db: PgTestDatabase) -> None:
    """Proves only that the **wait** is bounded: the third party keeps its lock as long as it likes, and the write
    fails with ``ExitStoreError`` (the exit stays due, entries stay refused). Nothing here bounds how long the third
    party keeps its lock."""
    store = store_of(db, lock_timeout=timedelta(milliseconds=200), statement_timeout=timedelta(seconds=2))
    assert store.append(opened(7)) == 1
    with db.engine.connect() as holder:
        transaction = holder.begin()
        holder.execute(text("SELECT last_seq FROM tia.exit_journal_head FOR UPDATE"))
        started = time.monotonic()
        with pytest.raises(ExitStoreError):
            store.append(opened(8))
        waited = time.monotonic() - started
        still_taken = holder.execute(text("SELECT count(*) FROM pg_locks WHERE pid = pg_backend_pid()")).scalar_one()
        transaction.rollback()
    assert waited < 5, waited
    assert still_taken > 0, "the third party's lock was still taken when the write gave up"
    assert [n for n, _ in store.read_after(0)] == [1]
    assert store.append(opened(8)) == 2


# --- P9: migration ----------------------------------------------------------------------------------------------------


def test_the_exit_journal_migration_goes_down_and_up_again(pg_db: PgTestDatabase) -> None:
    config = Config()
    config.set_main_option("script_location", str(migrate.MIGRATIONS_DIR))
    (head,) = ScriptDirectory.from_config(config).get_heads()
    parent = ScriptDirectory.from_config(config).get_revision("0017").down_revision  # la sienne, pas la tête du moment
    assert isinstance(parent, str)

    def journal_tables(engine: Engine) -> int:
        with engine.connect() as connection:
            return int(
                connection.execute(
                    text("SELECT count(*) FROM pg_tables WHERE schemaname = 'tia' AND tablename LIKE 'exit_journal%'")
                ).scalar_one()
            )

    with pg_db.scratch() as engine:
        migrate.upgrade(engine, environment_kind=EnvironmentKind.SIMULATION)
        assert journal_tables(engine) == 2
        migrate.downgrade(engine, parent)
        assert migrate.current_revision(engine) == parent
        assert journal_tables(engine) == 0
        migrate.upgrade(engine, environment_kind=EnvironmentKind.SIMULATION)
        assert migrate.current_revision(engine) == head
        assert journal_tables(engine) == 2
