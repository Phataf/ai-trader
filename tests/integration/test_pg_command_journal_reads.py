"""Relectures du journal durable des commandes sur PostgreSQL (migration 0018) : intégralité, faits rendus au contrôle,
droits et migration. Les écritures sont dans ``test_pg_command_journal.py``.

**Intégralité** : un trou, une queue tronquée, une tête absente, une tête sans ligne ou une ligne incohérente se
refusent. Aucun de ces cas ne se lit ``PENDING`` : une commande partie ne redevient jamais envoyable. Une suite ``1..n``
ne montre pas, seule, que sa fin manque : la table ``tia.command_journal_heads`` garde le dernier numéro de chaque
commande, écrit par la même fonction dans la même transaction.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from datetime import timedelta

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError
from structlog.testing import capture_logs

from tests.factories import NOW
from tests.integration.pg_command_journal_support import (
    AT,
    CALL,
    EXPIRY,
    Maker,
    closed,
    journal,
    lease,
    moved_stop,
    ordered,
    parameters,
    refused_send,
    rows,
    tamper,
    written,
)
from tests.pg_support import PgTestDatabase, service_roles
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.runtime.command_journal import JournalEntriesReader
from traderia.storage.db import migrate
from traderia.storage.db import roles as r
from traderia.storage.db.command_journal import CommandJournalIntegrityError, MoveRefusal, PgCommandStates

pytestmark = pytest.mark.integration

S = CommandStatus
RELATIONS = ("command_transitions", "command_journal_heads", "command_states")


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def account() -> str:
    return f"sim-{uuid.uuid4().hex[:12]}"


def control(db: PgTestDatabase) -> PgCommandStates:
    return PgCommandStates(db.as_role("tia_control"))


# --- intégralité ------------------------------------------------------------------------------------------------------

DAMAGE = {
    "derniere-ligne-absente": "DELETE FROM tia.command_transitions WHERE command_id = :c AND seq = 2",
    "trou": "DELETE FROM tia.command_transitions WHERE command_id = :c AND seq = 1",
    "toutes-les-lignes-absentes": "DELETE FROM tia.command_transitions WHERE command_id = :c",
    "tete-absente": "DELETE FROM tia.command_journal_heads WHERE command_id = :c",
    "tete-en-avance": "UPDATE tia.command_journal_heads SET last_seq = 3 WHERE command_id = :c",
    "chaine-rompue": "UPDATE tia.command_transitions SET before_status = 'UNKNOWN', after_status = 'FAILED' "
    "WHERE command_id = :c AND seq = 2",
    "compte-change": "UPDATE tia.command_transitions SET account_ref = 'sim-autre' WHERE command_id = :c AND seq = 2",
}
damaged = pytest.mark.parametrize("damage", list(DAMAGE.values()), ids=list(DAMAGE))
AT_THE_SEND_POINT = {name: sql for name, sql in DAMAGE.items() if name != "chaine-rompue"}
"""Ce que la fonction voit au point d'envoi : la dernière ligne et la tête. Une rupture plus ancienne se voit à la
relecture entière du compte, que le contrôle fait avant de juger chaque entrée."""


def refused_reading(read: Callable[[], object], account: str, command_id: uuid.UUID) -> None:
    with capture_logs() as logs, pytest.raises(CommandJournalIntegrityError):
        read()
    (log,) = [log for log in logs if log["event"] == "command_journal.integrity_broken"]
    assert (log["log_level"], log["account_ref"]) == ("critical", account)
    assert log["command_ids"] == [str(command_id)]


@damaged
@pytest.mark.parametrize("make", [ordered, closed])
def test_a_damaged_sequence_is_refused_and_never_reads_as_pending(
    db: PgTestDatabase, account: str, make: Maker, damage: str
) -> None:
    the_journal, the_command = journal(db, account), make(db, account)
    the_journal.through(the_command, S.SENDING, S.UNKNOWN)
    tamper(db, damage, the_command)
    cid = the_command.command_id
    refused_reading(lambda: the_journal.status(cid), account, cid)
    refused_reading(lambda: control(db).states_of([cid]), account, cid)


@damaged
@pytest.mark.parametrize("make", [ordered, closed])
def test_one_damaged_sequence_makes_the_journal_of_the_account_uncertain(
    db: PgTestDatabase, account: str, make: Maker, damage: str
) -> None:
    """Le contrôle ne juge plus aucune entrée du compte : le fait est absent, jamais « rien en cours »."""
    the_journal, the_command = journal(db, account), make(db, account)
    the_journal.through(the_command, S.SENDING, S.UNKNOWN)
    ordered(db, account)
    tamper(db, damage, the_command)
    refused_reading(lambda: control(db).entries(account), account, the_command.command_id)
    assert JournalEntriesReader(control(db), clock=FixedClock(AT)).unsettled_entries(account, as_of=AT) is None


@damaged
def test_a_damaged_command_never_leaves_again(db: PgTestDatabase, account: str, damage: str) -> None:
    """La fonction elle-même refuse un nouveau départ : le répartiteur n'a pas à avoir relu."""
    the_journal, close = journal(db, account), closed(db, account)
    the_journal.through(close, S.SENDING, S.UNKNOWN)
    tamper(db, damage, close)
    before = written(db, close)
    assert refused_send(the_journal, close) is MoveRefusal.STATE_CHANGED
    assert written(db, close) == before


@pytest.mark.parametrize("damage", list(AT_THE_SEND_POINT.values()), ids=list(AT_THE_SEND_POINT))
def test_a_damaged_command_lets_no_other_entry_leave(db: PgTestDatabase, account: str, damage: str) -> None:
    the_journal, close, order = journal(db, account), closed(db, account), ordered(db, account)
    the_journal.through(close, S.SENDING, S.UNKNOWN)
    tamper(db, damage, close)
    assert refused_send(the_journal, order) is MoveRefusal.JOURNAL_UNCERTAIN
    the_journal.through(moved_stop(db, account), S.SENDING)  # une sortie saine part


@damaged
def test_the_sweep_goes_on_around_a_damaged_command(db: PgTestDatabase, account: str, damage: str) -> None:
    """Une suite abîmée se dit, critique, et ne retient pas les autres sorties échues."""
    the_journal = journal(db, account)
    broken, close = closed(db, account), closed(db, account)
    the_journal.through(broken, S.SENDING, S.UNKNOWN)
    tamper(db, damage, broken)
    with capture_logs() as logs:
        assert the_journal.expire_overdue(account, EXPIRY) == (close.command_id,)
    (log,) = [log for log in logs if log["event"] == "command_journal.integrity_broken"]
    assert (log["log_level"], log["command_ids"]) == ("critical", [str(broken.command_id)])


def test_the_damage_of_one_account_does_not_touch_another(db: PgTestDatabase, account: str) -> None:
    other = f"{account}-b"
    broken, order = closed(db, other), ordered(db, account)
    journal(db, other).through(broken, S.SENDING, S.UNKNOWN)
    tamper(db, DAMAGE["trou"], broken)
    assert [state.command_id for state in control(db).entries(account)] == [order.command_id]


# --- faits rendus au contrôle et au connecteur ------------------------------------------------------------------------


def test_the_entries_of_an_account_are_read_with_their_last_state(db: PgTestDatabase, account: str) -> None:
    the_journal = journal(db, account)
    filled, waiting = ordered(db, account), ordered(db, account)
    the_journal.through(filled, S.SENDING, S.FILLED)
    closed(db, account)  # une sortie n'est pas une entrée
    states = {state.command_id: state for state in control(db).entries(account)}
    assert set(states) == {filled.command_id, waiting.command_id}
    done, pending = states[filled.command_id], states[waiting.command_id]
    assert (done.status, done.seq, done.noted_at, done.reason) == (S.FILLED, 2, AT, "préparation")
    assert (pending.status, pending.seq, pending.noted_at, pending.reason) == (S.PENDING, 0, None, None)
    assert (pending.kind, pending.created_at, pending.expires_at) == ("order", NOW, EXPIRY)


@pytest.mark.parametrize("path", [(), (S.SENDING,), (S.SENDING, S.UNKNOWN)])
def test_an_entry_without_outcome_counts_as_unsettled(
    db: PgTestDatabase, account: str, path: tuple[CommandStatus, ...]
) -> None:
    order = ordered(db, account)
    journal(db, account).through(order, *path)
    reader = JournalEntriesReader(control(db), clock=FixedClock(AT))
    fact = reader.unsettled_entries(account, as_of=AT)
    assert fact is not None
    assert fact.command_ids == (order.command_id,)


@pytest.mark.parametrize(("after_outcome", "counted"), [(timedelta(microseconds=1), False), (timedelta(0), True)])
def test_an_entry_settled_before_the_reading_no_longer_counts(
    db: PgTestDatabase, account: str, after_outcome: timedelta, counted: bool
) -> None:
    order = ordered(db, account)
    journal(db, account).through(order, S.SENDING, S.FILLED)  # issue notée à ``AT``
    as_of = AT + after_outcome
    fact = JournalEntriesReader(control(db), clock=FixedClock(as_of)).unsettled_entries(account, as_of=as_of)
    assert fact is not None
    assert (order.command_id in fact.command_ids) is counted


def test_an_expired_entry_no_longer_counts(db: PgTestDatabase, account: str) -> None:
    ordered(db, account)
    journal(db, account).expire_overdue(account, EXPIRY)
    later = EXPIRY + timedelta(seconds=1)
    fact = JournalEntriesReader(control(db), clock=FixedClock(later)).unsettled_entries(account, as_of=later)
    assert fact is not None
    assert fact.command_ids == ()


def test_states_are_read_at_once_on_the_connection_of_the_caller(db: PgTestDatabase, account: str) -> None:
    """Le seul emplacement du groupe est déjà tenu par l'appelant : une seconde connexion n'arriverait jamais."""
    the_journal = journal(db, account)
    sent, waiting = closed(db, account), closed(db, account)
    the_journal.through(sent, S.SENDING, S.REJECTED)
    alone = create_engine(db.url(), pool_size=1, max_overflow=0, pool_timeout=2, hide_parameters=True)
    try:
        with alone.begin() as connection:
            connection.execute(text("SET LOCAL ROLE tia_control"))
            found = PgCommandStates(alone).states_of(
                [sent.command_id, waiting.command_id, uuid7()], connection=connection
            )
    finally:
        alone.dispose()
    assert {cid: state.status for cid, state in found.items()} == {
        sent.command_id: S.REJECTED,
        waiting.command_id: S.PENDING,
    }


def test_the_last_stop_move_is_read_for_the_position_of_the_account(db: PgTestDatabase, account: str) -> None:
    held = lease(db, account)
    first, second, asked = (moved_stop(db, account, position_ticket=71) for _ in range(3))
    elsewhere, never_sent = moved_stop(db, account, position_ticket=72), moved_stop(db, account, position_ticket=73)
    close = closed(db, account, position_ticket=73)
    for offset, moved in enumerate((first, second, elsewhere, close)):
        when = AT + timedelta(seconds=offset)
        journal(db, account, held=held, now=when).through(moved, S.SENDING, S.UNKNOWN)
    the_journal = journal(db, account, held=held)
    assert the_journal.last_stop_move(account, 71, asked.command_id) == AT + timedelta(seconds=1)
    assert the_journal.last_stop_move(account, 71, second.command_id) == AT
    assert the_journal.last_stop_move(account, 72, elsewhere.command_id) is None  # la commande elle-même ne compte pas
    assert the_journal.last_stop_move(account, 73, never_sent.command_id) is None  # une fermeture n'en est pas un


# --- droits -----------------------------------------------------------------------------------------------------------


def privileges(db: PgTestDatabase, role: str, relation: str) -> set[str]:
    with db.engine.connect() as connection:
        return {
            kind
            for kind in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
            if connection.execute(
                text("SELECT has_table_privilege(:r, :t, :p)"), {"r": role, "t": f"tia.{relation}", "p": kind}
            ).scalar_one()
        }


@pytest.mark.parametrize("relation", RELATIONS)
def test_the_effective_rights_are_exactly_the_declared_ones(db: PgTestDatabase, relation: str) -> None:
    found = {role: privileges(db, role, relation) for role in (*service_roles(), "public")}
    readers = {
        "command_transitions": {"tia_exec", "tia_control", "tia_ops"},
        "command_journal_heads": {"tia_exec", "tia_control", "tia_ops"},
        # elle lit les commandes : réservée aux deux lecteurs de l'identité des comptes (0014)
        "command_states": {"tia_exec", "tia_control"},
    }[relation]
    assert found == {role: {"SELECT"} if role in readers else set() for role in found}
    assert set(r.COMMAND_JOURNAL_READERS[relation]) == readers


@pytest.mark.parametrize("role", sorted({*service_roles()} - {"tia_exec"}))
def test_only_the_connector_may_call_the_function(db: PgTestDatabase, account: str, role: str) -> None:
    held, close = lease(db, account), closed(db, account)
    with pytest.raises(DBAPIError, match="permission denied"), db.as_role(role).begin() as connection:
        connection.execute(CALL, parameters(held, close))
    assert rows(db, close) == []


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE tia.command_transitions SET reason = 'x'",
        "DELETE FROM tia.command_transitions",
        "TRUNCATE tia.command_transitions",
        "UPDATE tia.command_journal_heads SET last_seq = last_seq + 1",
        "UPDATE tia.command_journal_heads SET last_seq = last_seq - 1",
        "DELETE FROM tia.command_journal_heads",
        "TRUNCATE tia.command_journal_heads",
    ],
)
def test_no_line_is_changed_nor_erased_even_by_the_administrator(db: PgTestDatabase, account: str, sql: str) -> None:
    close = closed(db, account)
    journal(db, account).through(close, S.SENDING, S.UNKNOWN)
    for engine in (db.engine, db.as_role("tia_exec")):
        with pytest.raises(DBAPIError), engine.begin() as connection:
            connection.execute(text(sql))
    state = control(db).states_of([close.command_id])[close.command_id]
    assert (state.status, state.seq) == (S.UNKNOWN, 2)


def test_the_view_shows_no_signed_content(db: PgTestDatabase) -> None:
    with db.engine.connect() as connection:
        columns = set(
            connection.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'tia' AND table_name = 'command_states'"
                )
            ).scalars()
        )
    assert columns == {
        "command_id",
        "kind",
        "account_ref",
        "data_origin",
        "created_at",
        "expires_at",
        "seq",
        "status",
        "reason",
        "noted_at",
        "clock_stepped_back",
    }


# --- migration (la garde de provenance de la table est dans ``test_pg_environment.py``) -------------------------------


def journal_relations(engine: Engine) -> set[str]:
    with engine.connect() as connection:
        return set(
            connection.execute(
                text(
                    "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'tia' AND c.relname = ANY(:names) AND c.relkind IN ('r', 'v')"
                ),
                {"names": list(RELATIONS)},
            ).scalars()
        )


def test_the_migration_goes_down_and_up_again(pg_db: PgTestDatabase) -> None:
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, environment_kind=EnvironmentKind.SIMULATION)
        assert journal_relations(engine) == set(RELATIONS)
        migrate.downgrade(engine, "0017")
        assert journal_relations(engine) == set()
        migrate.upgrade(engine, environment_kind=EnvironmentKind.SIMULATION)
        assert journal_relations(engine) == set(RELATIONS)


def test_the_migration_does_not_go_down_over_written_lines(pg_db: PgTestDatabase, account: str) -> None:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        close = closed(database, account)
        journal(database, account).through(close, S.SENDING)
        with pytest.raises(DBAPIError, match="descente refusée"):
            migrate.downgrade(database.engine, "0017")
        assert written(database, close) == [(1, "SENDING")]
