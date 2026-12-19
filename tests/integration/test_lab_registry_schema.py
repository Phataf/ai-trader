"""Migration 0002 : registre du laboratoire (jalon 2.2), éprouvé sur des bases jetables seulement.

Montée, descente et remontée ; garde des tables provisoires ; refus de détruire un registre non vide ; droits par
rôle ; ajout seul. Les règles d'exposition, de statuts et de liaisons sont dans ``test_lab_registry_rules.py``.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from tests.pg_support import PgTestDatabase
from traderia.lab.registry import InstrumentEquivalence, PgLabRegistry
from traderia.storage.db import migrate
from traderia.storage.db import roles as r

pytestmark = pytest.mark.integration


def _tables(engine: Engine) -> set[str]:
    with engine.connect() as connection:
        rows = connection.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'lab'")).scalars()
        return set(rows)


def refused(engine: Engine, sql: str) -> str:
    with pytest.raises(DBAPIError) as caught, engine.begin() as connection:
        connection.execute(text(sql))
    return str(caught.value.orig)


def test_0002_replaces_the_placeholders_and_goes_down_and_up_again(pg_db: PgTestDatabase) -> None:
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, "0001")
        assert _tables(engine) == set(r.LAB_TABLES)
        migrate.upgrade(engine, "0002")
        assert migrate.current_revision(engine) == "0002"
        assert _tables(engine) == set(r.LAB_REGISTRY_TABLES)
        migrate.downgrade(engine, "0001")
        assert _tables(engine) == set(r.LAB_TABLES)
        with engine.connect() as connection:
            functions = connection.execute(
                text("SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE nspname='lab'")
            ).scalar_one()
            agent = connection.execute(
                text("SELECT has_table_privilege('tia_agent', 'lab.knowledge_entries', 'SELECT')")
            ).scalar_one()
        assert functions == 0 and agent  # 0001 à l'identique, droits compris
        migrate.upgrade(engine, "0002")
        assert _tables(engine) == set(r.LAB_REGISTRY_TABLES)


def test_0002_refuses_non_empty_placeholders_and_changes_nothing(pg_db: PgTestDatabase) -> None:
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, "0001")
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO lab.knowledge_entries (item_id, data_origin, payload, payload_sha256) "
                    "VALUES ('k', 'SIMULATED', '{}', repeat('0', 64))"
                )
            )
        with pytest.raises(DBAPIError, match="reprise distincte requise"):
            migrate.upgrade(engine, "0002")
        assert migrate.current_revision(engine) == "0001"
        assert _tables(engine) == set(r.LAB_TABLES)


def test_the_downgrade_refuses_to_destroy_a_non_empty_registry(pg_db: PgTestDatabase) -> None:
    item = InstrumentEquivalence.model_validate(
        {
            "price_source": "xm-demo",
            "symbol": "XAUUSD",
            "revision": 1,
            "underlying": "metal:XAU/USD",
            "declared_by": "LAB_AGENT",
            "declared_at": datetime(2026, 12, 7, tzinfo=UTC),
            "evidence_kind": "SYMBOL_SPEC",
            "evidence_ref": "tia.symbol_specs xm-demo-a XAUUSD",
            "evidence_fields": {"currency_base": "XAU", "currency_profit": "USD"},
            "justification": "currency_base XAU, currency_profit USD",
        }
    )
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, "0002")
        PgLabRegistry(engine).declare_equivalence(item)
        with pytest.raises(DBAPIError, match="résultats à préserver"):
            migrate.downgrade(engine, "0001")
        assert migrate.current_revision(engine) == "0002"


@pytest.mark.parametrize(
    ("role", "sql"),
    [
        ("tia_agent", "SELECT count(*) FROM lab.experiments"),
        ("tia_agent", "SELECT count(*) FROM lab.data_exposures"),
        ("tia_agent", "INSERT INTO lab.knowledge_revisions (knowledge_id) VALUES (gen_random_uuid())"),
        ("tia_ui", "INSERT INTO lab.experiments (experiment_id) VALUES (gen_random_uuid())"),
        ("tia_ops", "INSERT INTO lab.experiments (experiment_id) VALUES (gen_random_uuid())"),
        ("tia_ops", "INSERT INTO lab.data_exposures (exposure_id) VALUES (gen_random_uuid())"),
        ("tia_exec", "SELECT count(*) FROM lab.results"),
        ("tia_control", "SELECT count(*) FROM lab.results"),
        ("tia_strategy", "SELECT count(*) FROM lab.strategies"),
        ("tia_lab", "DELETE FROM lab.results"),
        ("tia_lab", "UPDATE lab.data_exposures SET evidence = 'x'"),
        ("tia_lab", "TRUNCATE lab.instrument_equivalences"),
        ("tia_lab", "CREATE TABLE lab.extra (x int)"),
    ],
)
def test_lab_least_privilege_refusals(pg_db: PgTestDatabase, role: str, sql: str) -> None:
    assert "permission denied" in refused(pg_db.as_role(role), sql)


@pytest.mark.parametrize("table", r.LAB_REGISTRY_TABLES)
def test_every_registry_table_is_append_only_even_for_its_owner(pg_db: PgTestDatabase, table: str) -> None:
    # TRUNCATE est refusé même au propriétaire des objets ; UPDATE et DELETE sur de vraies lignes sont éprouvés dans
    # test_lab_registry_rules.py, ici la présence des deux déclencheurs suffit.
    assert "ajout seul" in refused(pg_db.engine, "TRUNCATE lab." + table + " CASCADE")
    with pg_db.engine.connect() as connection:
        triggers = connection.execute(
            text(
                "SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'lab' AND c.relname = :t AND t.tgname IN (:a, :b)"
            ),
            {"t": table, "a": f"{table}_append_only", "b": f"{table}_no_truncate"},
        ).scalar_one()
    assert triggers == 2


@pytest.mark.parametrize("table", r.LAB_REGISTRY_TABLES)
def test_every_registry_table_gets_its_recorded_at_from_the_server_first(pg_db: PgTestDatabase, table: str) -> None:
    """``a0_recorded_at`` est le premier déclencheur BEFORE INSERT de chaque table (ordre des noms) : tout contrôle
    qui lit ``recorded_at`` voit l'instant d'insertion posé par la base, jamais une valeur du client."""
    with pg_db.engine.connect() as connection:
        names = connection.execute(
            text(
                "SELECT t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'lab' AND c.relname = :t AND NOT t.tgisinternal "
                'AND (t.tgtype & 2) <> 0 AND (t.tgtype & 4) <> 0 ORDER BY t.tgname COLLATE "C"'
            ),
            {"t": table},
        ).scalars()
        assert next(iter(names)) == "a0_recorded_at"


@pytest.mark.parametrize("table", r.LAB_REGISTRY_TABLES)
def test_grants_follow_the_roles_matrix(pg_db: PgTestDatabase, table: str) -> None:
    with pg_db.engine.connect() as connection:
        for role in r.SERVICE_ROLES:
            for privilege, expected in (
                ("SELECT", role in r.lab_select_roles(table) and role != r.UI_ROLE),  # tia_ui : test_pg_ui_grants
                ("INSERT", role in r.lab_insert_roles(table)),
                ("UPDATE", False),
                ("DELETE", False),
                ("TRUNCATE", False),
            ):
                granted = connection.execute(
                    text("SELECT has_table_privilege(:role, :table, :privilege)"),
                    {"role": role, "table": f"lab.{table}", "privilege": privilege},
                ).scalar_one()
                assert granted is expected, (role, table, privilege)
