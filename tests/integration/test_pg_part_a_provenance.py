"""Les gardes de provenance propres aux deux tables de la partie A (ADR 0048, amendements 1 et 2).

La garde commune (migration 0003) lit ``payload``, que ces tables n'ont pas : elles en sont exemptées. Une exemption ne
vaut que si la garde propre existe et refuse. Bases jetables, données inventées.

- Une étiquette qui n'est pas celle de la base est refusée, jamais corrigée. Une base sans type refuse tout.
- L'émetteur des sorties n'a pas le droit d'étiqueter ``tia.position_tickets`` : la base écrit alors la sienne, et
  aucune fermeture n'attend pour une étiquette.

Les étiquettes refusées ici sont admises par les contraintes des tables, et garde et contrainte rendent le même code
d'erreur : seul le message prouve que la garde a refusé.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime, timedelta
from typing import Final

import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from tests.pg_support import PgTestDatabase
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db import roles as r
from traderia.storage.db.environment import read_environment_kind
from traderia.storage.db.records import ContractStore

pytestmark = pytest.mark.integration

AT = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
ROW, BEFORE, INSERT = 1, 2, 4  # bits de ``pg_trigger.tgtype``
FOREIGN_KEY = "23503"


@pytest.fixture(scope="module")
def operational(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.OPERATIONAL) as database:
        yield database


@pytest.fixture(scope="module")
def without_a_kind(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    """Une base migrée dont le type a disparu : seul l'administrateur d'une base jetable peut l'effacer."""
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        with database.engine.begin() as admin:
            admin.execute(text("SET LOCAL session_replication_role = replica"))
            admin.execute(text("DELETE FROM tia.environment"))
        with database.engine.connect() as connection:
            assert read_environment_kind(connection) is None
        yield database


def add_release(engine: Engine, origin: str | None) -> None:
    """La garde agit avant la clé étrangère : la commande n'a pas besoin d'exister pour être refusée par elle."""
    values = {"c": uuid.uuid4(), "p": uuid.uuid4(), "t": AT, "u": AT + timedelta(seconds=10), "o": origin}
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO tia.stop_move_releases (command_id, account_ref, position_ticket, first_reading_id, "
                "first_started_at, first_ended_at, second_reading_id, second_started_at, second_ended_at, "
                "session_epoch, process_id, generation, data_origin) "
                "VALUES (:c, 'sim-a', 555, :c, :t, :t, :p, :u, :u, 1, :p, 1, :o)"
            ),
            values,
        )


def add_ticket(engine: Engine, origin: str | None) -> list[str]:
    """Écrit un ticket sous cette étiquette et rend celle que la base a gardée ; rien ne reste dans la base."""
    with engine.connect() as connection:
        connection.execute(
            text(
                "INSERT INTO tia.position_tickets (account_ref, position_ticket, position_identifier, data_origin) "
                "VALUES ('sim-a', 2, 1, :o)"
            ),
            {"o": origin},
        )
        kept = labels(connection)
        connection.rollback()
    return kept


def labels(connection: Connection) -> list[str]:
    kept = connection.execute(text("SELECT data_origin FROM tia.position_tickets WHERE account_ref = 'sim-a'"))
    return list(kept.scalars())


ADD: Final[Mapping[str, Callable[[Engine, str | None], object]]] = {
    r.STOP_MOVE_RELEASES_TABLE: add_release,
    r.POSITION_TICKETS_TABLE: add_ticket,
}


def refused(table: str, label: str, base: str) -> str:
    """Le message de la garde, et d'elle seule."""
    return re.escape(f"provenance {label} refusée dans tia.{table} (base {base})")


@pytest.mark.parametrize("table", ADD)
def test_each_table_is_exempt_only_with_its_reason_and_its_own_guard(pg_db: PgTestDatabase, table: str) -> None:
    guard = f"{table}_environment"
    assert guard in r.ENVIRONMENT_EXEMPT[table]
    assert table not in r.ENVIRONMENT_GUARDED
    with pg_db.engine.connect() as connection:
        triggers = connection.execute(
            text(
                "SELECT t.tgname, t.tgenabled, t.tgtype FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid "
                "WHERE t.tgrelid = to_regclass(:table) AND NOT t.tgisinternal AND p.proname = :guard"
            ),
            {"table": f"tia.{table}", "guard": guard},
        ).all()
    [(name, enabled, kind)] = triggers
    assert (name, enabled, kind) == (guard, "O", ROW | BEFORE | INSERT)


@pytest.mark.parametrize("table", ADD)
def test_a_simulation_base_refuses_an_xm_label(pg_db: PgTestDatabase, table: str) -> None:
    with pytest.raises(DBAPIError, match=refused(table, "XM_DEMO", "SIMULATION")):
        ADD[table](pg_db.engine, "XM_DEMO")


@pytest.mark.parametrize("table", ADD)
def test_an_operational_base_refuses_a_simulated_label(operational: PgTestDatabase, table: str) -> None:
    with pytest.raises(DBAPIError, match=refused(table, "SIMULATED", "OPERATIONAL")):
        ADD[table](operational.engine, "SIMULATED")


@pytest.mark.parametrize("label", ["XM_DEMO", "SIMULATED"])
@pytest.mark.parametrize("table", ADD)
def test_a_base_without_a_kind_refuses_every_label(without_a_kind: PgTestDatabase, table: str, label: str) -> None:
    with pytest.raises(DBAPIError, match=refused(table, label, "sans type")):
        ADD[table](without_a_kind.engine, label)


def test_a_base_without_a_kind_refuses_a_ticket_without_a_label(without_a_kind: PgTestDatabase) -> None:
    with pytest.raises(DBAPIError, match=refused(r.POSITION_TICKETS_TABLE, "absente", "sans type")):
        add_ticket(without_a_kind.engine, None)


def test_the_right_label_passes_both_guards(pg_db: PgTestDatabase, operational: PgTestDatabase) -> None:
    """Sans quoi les refus ci-dessus ne prouveraient rien de l'étiquette. La levée bute ensuite, et seulement, sur la
    commande qui n'existe pas."""
    for database, label in ((pg_db, "SIMULATED"), (operational, "XM_DEMO")):
        assert add_ticket(database.engine, label) == [label]
        with pytest.raises(DBAPIError) as stopped:
            add_release(database.engine, label)
        assert getattr(stopped.value.orig, "sqlstate", None) == FOREIGN_KEY


def test_the_signer_gives_no_label_and_the_base_writes_its_own(
    pg_db: PgTestDatabase, operational: PgTestDatabase
) -> None:
    """Le chemin d'une fermeture dont le ticket a changé, sous le rôle de l'émetteur, dans les deux types de base."""
    for database, label in ((pg_db, "SIMULATED"), (operational, "XM_DEMO")):
        engine = database.as_role("tia_control")
        with engine.connect() as connection:
            ContractStore(engine).position_tickets("sim-a", 1, 2, connection=connection)
            assert labels(connection) == [label]
            connection.rollback()
