"""Schéma PostgreSQL, moindre privilège et migrations (jalon 1.2 ; AC1-06, ADR 0006, 0033).

Chaque droit de la matrice ``traderia.storage.db.roles`` est vérifié dans le catalogue, et les refus importants par
de vraies requêtes exécutées sous le rôle de service (``SET ROLE``).
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from tests.integration import test_source_quarantine as quarantine
from tests.pg_support import PgTestDatabase
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db import migrate
from traderia.storage.db import roles as r

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)

SIMULATION = EnvironmentKind.SIMULATION


def refused(engine: Engine, sql: str, params: dict[str, Any] | None = None) -> str:
    with pytest.raises(DBAPIError) as caught, engine.begin() as connection:
        connection.execute(text(sql), params or {})
    return str(caught.value.orig)


def payload(value: str = "{}") -> dict[str, str]:
    return {"payload": value, "sha": hashlib.sha256(value.encode()).hexdigest()}


def privilege(db: PgTestDatabase, role: str, table: str, kind: str) -> bool:
    with db.engine.connect() as connection:
        return bool(
            connection.execute(
                text("SELECT has_table_privilege(:r, :t, :k)"), {"r": role, "t": table, "k": kind}
            ).scalar_one()
        )


# --- matrice des droits ------------------------------------------------------------------------------------------


def test_privilege_matrix_matches_the_roles_module(pg_db: PgTestDatabase) -> None:
    mismatches = []
    for table in r.ALL_TABLES:
        for role in r.SERVICE_ROLES:
            expected = {
                # tia_ui : test_pg_ui_grants. Tables d'identité : tia_control et tia_exec seuls (V17-g) ; chaque refus
                # est éprouvé par une vraie requête (42501) dans test_pg_identity_confidentiality.
                "SELECT": role in r.select_roles(table)
                and role != r.UI_ROLE
                and (table not in r.UI_IDENTITY_TABLES or role in r.IDENTITY_READERS),
                "INSERT": role in r.INSERT_GRANTS.get(table, ()),
                "DELETE": False,
                "TRUNCATE": False,
                "REFERENCES": False,
                "TRIGGER": False,
            }
            for kind, allowed in expected.items():
                if privilege(pg_db, role, f"tia.{table}", kind) != allowed:
                    mismatches.append((role, table, kind, allowed))
    assert mismatches == []


def test_no_service_role_can_update_an_append_only_table(pg_db: PgTestDatabase) -> None:
    with pg_db.engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT grantee, table_name FROM information_schema.column_privileges "
                "WHERE table_schema = 'tia' AND privilege_type = 'UPDATE' AND grantee = ANY(:roles)"
            ),
            {"roles": list(r.SERVICE_ROLES)},
        ).all()
    assert {table for _, table in rows} <= set(r.MUTABLE)
    for role, table in rows:
        assert role in r.INSERT_GRANTS[table]


def test_every_security_definer_function_is_pinned_owned_and_closed_to_public(pg_db: PgTestDatabase) -> None:
    """Toute fonction ``SECURITY DEFINER`` des schémas ``tia`` et ``lab`` (0003, 0006, 0007 et suivantes) : chemin de
    recherche figé commençant par ``pg_catalog``, propriétaire ``tia_owner``, aucun ``EXECUTE`` pour ``PUBLIC``. Les
    fonctions de la 0007 placent en outre ``pg_temp`` en dernier."""
    with pg_db.engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT n.nspname || '.' || p.proname, pg_get_userbyid(p.proowner), "
                "coalesce(p.proconfig, ARRAY[]::text[]), has_function_privilege('public', p.oid, 'EXECUTE') "
                "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname IN ('tia', 'lab') AND p.prosecdef ORDER BY 1"
            )
        ).all()
    assert {name for name, *_ in rows} >= {f"tia.{name}" for name in r.BUDGET_FUNCTION_ROLES}
    deviations = []
    for name, owner, config, public in rows:
        paths = [c.removeprefix("search_path=") for c in config if c.startswith("search_path=")]
        if owner != r.OWNER_ROLE or public or len(paths) != 1 or not paths[0].startswith("pg_catalog"):
            deviations.append((name, owner, config, public))
        if name.removeprefix("tia.") in r.BUDGET_FUNCTION_ROLES and paths != ["pg_catalog, tia, pg_temp"]:
            deviations.append((name, owner, config, public))
    assert deviations == []


def test_every_append_only_table_has_its_triggers(pg_db: PgTestDatabase) -> None:
    with pg_db.engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT c.relname, t.tgname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace JOIN pg_proc p ON p.oid = t.tgfoid "
                "WHERE n.nspname = 'tia' AND p.proname = 'forbid_change' AND t.tgenabled = 'O'"
            )
        ).all()
    found = {(table, name) for table, name in rows}
    for table in r.APPEND_ONLY:
        assert (table, f"{table}_append_only") in found
        assert (table, f"{table}_no_truncate") in found


def test_service_roles_cannot_connect_as_superuser_or_create(pg_db: PgTestDatabase) -> None:
    with pg_db.engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT rolname, rolsuper, rolcreatedb, rolcreaterole, rolbypassrls, rolreplication "
                "FROM pg_roles WHERE rolname = ANY(:roles)"
            ),
            {"roles": [*r.SERVICE_ROLES, r.OWNER_ROLE]},
        ).all()
        owner_login = connection.execute(
            text("SELECT rolcanlogin FROM pg_roles WHERE rolname = :o"), {"o": r.OWNER_ROLE}
        ).scalar_one()
    assert len(rows) == len(r.SERVICE_ROLES) + 1
    assert all(not any(flags) for _, *flags in rows)
    assert owner_login is False
    for role in r.SERVICE_ROLES:
        assert not privilege(pg_db, role, "tia.queue_acl", "INSERT")


# --- refus réels sous le rôle de service -------------------------------------------------------------------------


def test_owner_itself_cannot_modify_or_truncate_an_append_only_table(pg_db: PgTestDatabase) -> None:
    owner = pg_db.as_role(r.OWNER_ROLE)
    key = uuid.uuid4()
    with owner.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO tia.kill_switch_commands (command_id, level, origin, issued_at, payload, payload_sha256) "
                "VALUES (:id, 'FLATTEN', 'OWNER', :at, :payload, :sha)"
            ),
            {"id": key, "at": NOW, **payload()},
        )
    assert "ajout seul" in refused(
        owner, "UPDATE tia.kill_switch_commands SET level = 'NONE' WHERE command_id = :id", {"id": key}
    )
    assert "ajout seul" in refused(owner, "DELETE FROM tia.kill_switch_commands WHERE command_id = :id", {"id": key})
    assert "ajout seul" in refused(owner, "TRUNCATE tia.kill_switch_commands CASCADE")


@pytest.mark.parametrize(
    ("role", "sql"),
    [
        (
            "tia_strategy",
            "INSERT INTO tia.commands (command_id, kind, comment) VALUES (gen_random_uuid(), 'order', 'x')",
        ),
        ("tia_agent", "INSERT INTO tia.risk_decisions (decision_id) VALUES (gen_random_uuid())"),
        ("tia_exec", "INSERT INTO tia.document_registry (stream) VALUES ('x')"),
        ("tia_lab", "SELECT count(*) FROM tia.order_commands"),
        ("tia_lab", "SELECT count(*) FROM tia.loss_budget_journal"),
        ("tia_ui", "INSERT INTO tia.alerts (alert_id) VALUES (gen_random_uuid())"),
        ("tia_control", "DELETE FROM tia.document_registry"),
        ("tia_ops", "UPDATE tia.audit_events SET body_json = '{}'"),
        ("tia_exec", "INSERT INTO tia.queue_acl VALUES ('exec.commands', 'tia_exec', true, true)"),
        ("tia_strategy", "CREATE TABLE tia.extra (x int)"),
        ("tia_lab", "INSERT INTO lab.experiments (experiment_id) VALUES (gen_random_uuid())"),
    ],
)
def test_least_privilege_refusals(pg_db: PgTestDatabase, role: str, sql: str) -> None:
    message = refused(pg_db.as_role(role), sql)
    assert "permission denied" in message or "null value" in message, message
    if "null value" in message:  # le laboratoire écrit dans son schéma : seul le contenu manquant est refusé
        assert role == "tia_lab"


def _trade_intent(engine: Engine, *, mode: str = "DEMO", origin: str = "XM_DEMO") -> None:
    intent = uuid.uuid4()
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO tia.intents (intent_id, kind) VALUES (:id, 'trade')"), {"id": intent})
        connection.execute(
            text(
                "INSERT INTO tia.trade_intents (intent_id, account_ref, mode, symbol, created_at, expires_at, "
                "data_origin, payload, payload_sha256) VALUES (:id, 'xm-demo-a', :mode, 'EURUSD', :at, :exp, :origin, "
                ":payload, :sha)"
            ),
            {"id": intent, "mode": mode, "origin": origin, "at": NOW, "exp": NOW + timedelta(minutes=1), **payload()},
        )


def test_schema_is_a_second_lock_on_real_mode(pg_db: PgTestDatabase) -> None:
    # base OPERATIONAL : la garde d'environnement (0003) y laisse passer XM_REAL, c'est la 0001 qui le refuse
    with pg_db.child(kind=EnvironmentKind.OPERATIONAL) as operational:
        _second_lock_on_real_mode(operational.as_role("tia_strategy"))


@pytest.mark.parametrize("origin", ["XM_DEMO", "XM_REAL"])
def test_the_source_quarantine_refuses_an_xm_origin(pg_db: PgTestDatabase, origin: str) -> None:
    """0011 : un contenu externe n'est jamais une observation XM."""
    writer = pg_db.as_role(r.SOURCES_SERVICE_ROLE)
    with pytest.raises(DBAPIError, match="règle data_origin"), writer.begin() as connection:
        connection.execute(quarantine.INSERT, quarantine.item(data_origin=origin))


def _second_lock_on_real_mode(strategy: Engine) -> None:
    _trade_intent(strategy)
    with pytest.raises(DBAPIError, match="check constraint"):
        _trade_intent(strategy, mode="REAL")
    with pytest.raises(DBAPIError, match="check constraint"):
        _trade_intent(strategy, origin="XM_REAL")


def test_referential_integrity_refuses_an_orphan_command(pg_db: PgTestDatabase) -> None:
    control = pg_db.as_role("tia_control")
    command = uuid.uuid4()
    with control.begin() as connection:
        connection.execute(
            text("INSERT INTO tia.commands (command_id, kind, comment) VALUES (:id, 'order', :c)"),
            {"id": command, "c": "tia-" + command.hex[:16]},
        )
    message = refused(
        control,
        "INSERT INTO tia.order_commands (command_id, intent_id, risk_decision_id, compliance_decision_id, account_ref, "
        "mode, symbol, comment, created_at, expires_at, key_id, payload, payload_sha256) VALUES (:id, :i, :rd, :cd, "
        "'xm-demo-a', 'DEMO', 'EURUSD', 'c', :at, :exp, 'k', :payload, :sha)",
        {
            "id": command,
            "i": uuid.uuid4(),
            "rd": uuid.uuid4(),
            "cd": uuid.uuid4(),
            "at": NOW,
            "exp": NOW + timedelta(minutes=1),
            **payload(),
        },
    )
    assert "foreign key" in message
    message = refused(
        control,
        "INSERT INTO tia.commands (command_id, kind, comment) VALUES (gen_random_uuid(), 'order', :c)",
        {"c": "tia-" + command.hex[:16]},
    )
    assert "duplicate key" in message  # un commentaire d'ordre n'identifie qu'une commande


# --- files et état des services (sécurité au niveau des lignes) -------------------------------------------------


def _enqueue(engine: Engine, queue: str, key: str, **extra: str) -> None:
    columns = ", ".join(["queue", "dedup_key", "body_json", *extra])
    values = ", ".join([":queue", ":key", "'{}'", *(f":{k}" for k in extra)])
    with engine.begin() as connection:
        connection.execute(
            text(f"INSERT INTO tia.queue_messages ({columns}) VALUES ({values})"),  # noqa: S608 - noms de test
            {"queue": queue, "key": key, **extra},
        )


def test_queue_producers_and_consumers_are_enforced_row_by_row(pg_db: PgTestDatabase) -> None:
    strategy, control, exec_ = (pg_db.as_role(x) for x in ("tia_strategy", "tia_control", "tia_exec"))
    key = uuid.uuid4().hex
    _enqueue(strategy, "control.intents", key)
    assert "row-level security" in refused(
        strategy,
        "INSERT INTO tia.queue_messages (queue, dedup_key, body_json) VALUES ('exec.commands', :k, '{}')",
        {"k": key},
    )
    with pytest.raises(DBAPIError, match="row-level security"):
        _enqueue(strategy, "control.intents", key + "-spoof", producer="tia_control")  # producteur usurpé
    with pytest.raises(DBAPIError, match="row-level security"):
        _enqueue(strategy, "control.intents", key + "-done", status="done")
    with exec_.connect() as connection:  # l'exécution ne voit pas les intentions
        assert (
            connection.execute(
                text("SELECT count(*) FROM tia.queue_messages WHERE dedup_key = :k"), {"k": key}
            ).scalar_one()
            == 0
        )
    with strategy.begin() as connection:  # le producteur ne réclame pas son propre message
        updated = connection.execute(
            text("UPDATE tia.queue_messages SET status = 'done', done_at = now() WHERE dedup_key = :k"), {"k": key}
        )
        assert updated.rowcount == 0
    with control.begin() as connection:
        updated = connection.execute(
            text("UPDATE tia.queue_messages SET status = 'done', done_at = now() WHERE dedup_key = :k"), {"k": key}
        )
        assert updated.rowcount == 1
    assert "permission denied" in refused(
        control, "UPDATE tia.queue_messages SET body_json = '[]' WHERE dedup_key = :k", {"k": key}
    )
    assert "permission denied" in refused(control, "DELETE FROM tia.queue_messages WHERE dedup_key = :k", {"k": key})


def test_a_service_writes_only_its_own_state_row(pg_db: PgTestDatabase) -> None:
    exec_, control = pg_db.as_role("tia_exec"), pg_db.as_role("tia_control")
    with exec_.begin() as connection:
        connection.execute(
            text("INSERT INTO tia.service_states (service, status, heartbeat_at) VALUES ('tia_exec', 'UP', :t)"),
            {"t": NOW},
        )
    assert "row-level security" in refused(
        exec_, "INSERT INTO tia.service_states (service, status, heartbeat_at) VALUES ('tia_control', 'UP', now())"
    )
    with control.begin() as connection:
        changed = connection.execute(text("UPDATE tia.service_states SET status = 'DOWN' WHERE service = 'tia_exec'"))
        assert changed.rowcount == 0
        seen = connection.execute(text("SELECT status FROM tia.service_states WHERE service = 'tia_exec'")).scalar_one()
    assert seen == "UP"


# --- migrations ---------------------------------------------------------------------------------------------------


def test_migrations_go_up_down_and_up_again_and_are_idempotent(pg_db: PgTestDatabase) -> None:
    with pg_db.scratch() as engine:
        assert migrate.current_revision(engine) is None
        migrate.upgrade(engine, environment_kind=SIMULATION)
        migrate.upgrade(engine, environment_kind=SIMULATION)  # sans effet
        assert migrate.current_revision(engine) == "0017"
        with engine.begin() as connection:  # base peuplée avant la descente
            connection.execute(text("INSERT INTO tia.intents (intent_id, kind) VALUES (gen_random_uuid(), 'trade')"))
        migrate.downgrade(engine, "base")
        assert migrate.current_revision(engine) is None
        with engine.connect() as connection:
            schemas = connection.execute(text("SELECT nspname FROM pg_namespace WHERE nspname IN ('tia', 'lab')")).all()
            kept = connection.execute(
                text("SELECT count(*) FROM pg_roles WHERE rolname = ANY(:roles)"), {"roles": list(r.SERVICE_ROLES)}
            ).scalar_one()
        assert schemas == [] and kept == len(r.SERVICE_ROLES)  # rôles de grappe conservés
        migrate.upgrade(engine, environment_kind=SIMULATION)
        assert migrate.current_revision(engine) == "0017"


def test_a_failed_migration_leaves_nothing_behind(pg_db: PgTestDatabase) -> None:
    with pg_db.scratch() as engine:
        with engine.begin() as connection:  # obstacle : un schéma tia préexistant fait échouer la migration
            connection.execute(text("CREATE SCHEMA tia"))
        with pytest.raises(DBAPIError, match="already exists"):
            migrate.upgrade(engine, environment_kind=SIMULATION)
        assert migrate.current_revision(engine) is None
        with engine.connect() as connection:
            assert connection.execute(text("SELECT count(*) FROM pg_namespace WHERE nspname = 'lab'")).scalar_one() == 0
