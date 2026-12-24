"""Type d'environnement de la base et garde de provenance (migration 0003, ADR 0034 § 3).

Une base ``OPERATIONAL`` n'accepte que des lignes XM dans les tables gardées, une base ``SIMULATION`` que des lignes
``SIMULATED`` ; ``EXTERNAL_HISTORICAL`` n'entre dans aucune. Le type s'inscrit une fois et ne se modifie jamais, même
par le propriétaire des objets ; un service dont le port ne correspond pas au type refuse de démarrer.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Iterator, Mapping
from datetime import UTC, datetime, timedelta
from functools import partial

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from tests.integration.test_pg_durable_readings import publish, seqs
from tests.pg_support import PgTestDatabase
from traderia.core.contracts.enums import DataOrigin
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db import migrate
from traderia.storage.db import roles as r
from traderia.storage.db.environment import EnvironmentStartupRefusedError, check_startup, read_environment_kind

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
OPERATIONAL = EnvironmentKind.OPERATIONAL
SIMULATION = EnvironmentKind.SIMULATION


@pytest.fixture(scope="module")
def operational(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=OPERATIONAL) as database:
        yield database


def _payload(body: Mapping[str, object]) -> dict[str, str]:
    text_ = json.dumps(body, sort_keys=True)
    return {"payload": text_, "sha": hashlib.sha256(text_.encode()).hexdigest()}


def _trade_intent(engine: Engine, origin: str) -> None:
    intent = uuid.uuid4()
    with engine.begin() as connection:
        connection.execute(text("INSERT INTO tia.intents (intent_id, kind) VALUES (:id, 'trade')"), {"id": intent})
        connection.execute(
            text(
                "INSERT INTO tia.trade_intents (intent_id, account_ref, mode, symbol, created_at, expires_at, "
                "data_origin, payload, payload_sha256) VALUES (:id, 'xm-demo-a', 'DEMO', 'EURUSD', :at, :exp, "
                ":origin, :payload, :sha)"
            ),
            {"id": intent, "origin": origin, "at": NOW, "exp": NOW + timedelta(minutes=1), **_payload({})},
        )


def _symbol_spec(engine: Engine, origin: str | None) -> None:
    body: dict[str, object] = {"symbol": "EURUSD"} if origin is None else {"symbol": "EURUSD", "data_origin": origin}
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO tia.symbol_specs (account_ref, symbol, captured_at, payload, payload_sha256) "
                "VALUES ('xm-demo-a', :symbol, :at, :payload, :sha)"
            ),
            {"symbol": "EURUSD" + uuid.uuid4().hex[:6], "at": NOW, **_payload(body)},
        )


def _refused(action: Callable[[], None], match: str) -> None:
    with pytest.raises(DBAPIError, match=match):
        action()


# --- inscription du type ---------------------------------------------------------------------------------------


def test_each_database_carries_its_kind(pg_db: PgTestDatabase, operational: PgTestDatabase) -> None:
    for database, kind in ((pg_db, SIMULATION), (operational, OPERATIONAL)):
        with database.engine.connect() as connection:
            assert read_environment_kind(connection) is kind


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO tia.environment (singleton, kind) VALUES (true, 'OPERATIONAL')",
        "UPDATE tia.environment SET kind = 'OPERATIONAL'",
        "DELETE FROM tia.environment",
        "TRUNCATE tia.environment",
    ],
)
def test_the_kind_never_changes_even_for_the_owner_role(pg_db: PgTestDatabase, sql: str) -> None:
    owner = pg_db.as_role(r.OWNER_ROLE)
    with pytest.raises(DBAPIError, match="ne se modifie jamais"), owner.begin() as connection:
        connection.execute(text(sql))
    with pg_db.engine.connect() as connection:
        assert read_environment_kind(connection) is SIMULATION


def test_every_service_reads_the_kind_and_none_writes_it(pg_db: PgTestDatabase) -> None:
    for role in r.SERVICE_ROLES:
        engine = pg_db.as_role(role)
        with engine.connect() as connection:
            assert connection.execute(text("SELECT kind FROM tia.environment")).scalar_one() == "SIMULATION"
        if role == r.UI_ROLE:
            # Droits réduits de l'interface (migration 0012) : la colonne ``kind`` seulement, aucune fonction.
            with pytest.raises(DBAPIError, match="permission denied"), engine.connect() as connection:
                connection.execute(text("SELECT tia.environment_kind()"))
        else:
            with engine.connect() as connection:
                assert connection.execute(text("SELECT tia.environment_kind()")).scalar_one() == "SIMULATION"
        with pytest.raises(DBAPIError, match="permission denied"), engine.begin() as connection:
            connection.execute(text("UPDATE tia.environment SET kind = 'OPERATIONAL'"))


def test_migration_without_a_kind_fails_and_leaves_nothing(pg_db: PgTestDatabase) -> None:
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, "0002")
        with pytest.raises(RuntimeError, match="type d'environnement requis"):
            migrate.upgrade(engine)
        assert migrate.current_revision(engine) == "0002"
        with engine.connect() as connection:
            assert read_environment_kind(connection) is None
            assert connection.execute(text("SELECT to_regclass('tia.environment')")).scalar_one() is None


def test_0003_goes_down_and_up_again(pg_db: PgTestDatabase) -> None:
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, "0003", environment_kind=OPERATIONAL)  # la 0003 elle-même, pas la tête de chaîne
        assert migrate.current_revision(engine) == "0003"
        migrate.downgrade(engine, "0002")
        with engine.connect() as connection:
            assert read_environment_kind(connection) is None
            triggers = connection.execute(
                text("SELECT count(*) FROM pg_trigger WHERE tgname = 'a0_environment_origin'")
            ).scalar_one()
        assert triggers == 0
        migrate.upgrade(engine, environment_kind=SIMULATION)
        with engine.connect() as connection:
            assert read_environment_kind(connection) is SIMULATION


# --- garde de provenance ---------------------------------------------------------------------------------------


def test_every_guarded_table_has_the_guard_and_every_origin_column_is_guarded(pg_db: PgTestDatabase) -> None:
    with pg_db.engine.connect() as connection:
        guarded = {
            row[0]
            for row in connection.execute(
                text(
                    "SELECT c.relname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'tia' AND t.tgname = 'a0_environment_origin' AND t.tgenabled = 'O'"
                )
            )
        }
        origin_columns = connection.execute(
            text(
                "SELECT c.table_name, t.table_type FROM information_schema.columns c "
                "JOIN information_schema.tables t ON t.table_schema = c.table_schema AND t.table_name = c.table_name "
                "WHERE c.table_schema = 'tia' AND c.column_name = 'data_origin'"
            )
        ).all()
    with_origin_column = {name for name, kind in origin_columns if kind == "BASE TABLE"}
    # Une vue ne porte pas de déclencheur : celles qui exposent une provenance lisent une table gardée (migrations 0012
    # et 0018 ; ``command_transitions`` a sa propre garde). Les vues de la simulation (0019) ne rendent que SIMULATED.
    views_with_origin = {name for name, kind in origin_columns if kind == "VIEW"}
    assert {kind for _, kind in origin_columns} <= {"BASE TABLE", "VIEW"}
    assert views_with_origin == {r.UI_SNAPSHOT_VIEW, r.COMMAND_STATES_VIEW, *r.UI_SIMULATION_VIEW_COLUMNS}
    assert "account_snapshots" in guarded
    assert guarded == set(r.ENVIRONMENT_GUARDED)
    assert with_origin_column <= guarded | set(r.ENVIRONMENT_EXEMPT)
    # hors garde, justifiées dans roles
    assert set(r.ENVIRONMENT_EXEMPT) == {
        "costs",
        "model_calls",
        "source_items",
        "durable_readings",
        "command_transitions",
        "stop_move_releases",
        "position_tickets",
    }
    assert "costs" not in guarded  # un appel de modèle sur entrées simulées coûte de l'argent réel


def test_a_simulation_database_accepts_only_simulated_rows(pg_db: PgTestDatabase) -> None:
    strategy, collector = pg_db.as_role("tia_strategy"), pg_db.as_role("tia_exec")
    _trade_intent(strategy, "SIMULATED")
    _symbol_spec(collector, "SIMULATED")
    for origin in ("XM_DEMO", "EXTERNAL_HISTORICAL"):
        _refused(partial(_trade_intent, strategy, origin), "base SIMULATION")
        _refused(partial(_symbol_spec, collector, origin), "base SIMULATION")


def test_an_operational_database_accepts_only_xm_rows(operational: PgTestDatabase) -> None:
    strategy, collector = operational.as_role("tia_strategy"), operational.as_role("tia_exec")
    _trade_intent(strategy, "XM_DEMO")
    _symbol_spec(collector, "XM_DEMO")
    for origin in ("SIMULATED", "EXTERNAL_HISTORICAL"):
        _refused(partial(_trade_intent, strategy, origin), "base OPERATIONAL")
        _refused(partial(_symbol_spec, collector, origin), "base OPERATIONAL")


def test_a_row_without_a_readable_origin_is_refused(pg_db: PgTestDatabase, operational: PgTestDatabase) -> None:
    for database in (pg_db, operational):
        _refused(partial(_symbol_spec, database.as_role("tia_exec"), None), "provenance illisible")


def test_the_guard_also_binds_the_owner_role(operational: PgTestDatabase) -> None:
    owner = operational.as_role(r.OWNER_ROLE)
    _refused(partial(_symbol_spec, owner, "SIMULATED"), "base OPERATIONAL")


def test_costs_stay_outside_the_guard(operational: PgTestDatabase) -> None:
    body = {"scope": "SHARED", "note": "appel de modèle sur entrées simulées : dépense réelle"}
    with operational.as_role("tia_ops").begin() as connection:
        connection.execute(
            text(
                "INSERT INTO tia.costs (cost_id, scope, category, period_start, period_end, amount_usd, payload, "
                "payload_sha256) VALUES (gen_random_uuid(), 'SHARED', 'AI_MODEL', :at, :at, 0.01, :payload, :sha)"
            ),
            {"at": NOW, **_payload(body)},
        )


# --- refus de démarrer --------------------------------------------------------------------------------------------


def test_a_service_refuses_to_start_on_a_database_of_the_other_kind(
    pg_db: PgTestDatabase, operational: PgTestDatabase
) -> None:
    assert check_startup(operational.engine, DataOrigin.XM_DEMO) is OPERATIONAL
    assert check_startup(pg_db.engine, DataOrigin.SIMULATED) is SIMULATION
    with pytest.raises(EnvironmentStartupRefusedError, match="OPERATIONAL"):
        check_startup(operational.engine, DataOrigin.SIMULATED)
    with pytest.raises(EnvironmentStartupRefusedError, match="SIMULATION"):
        check_startup(pg_db.engine, DataOrigin.XM_DEMO)
    with pytest.raises(EnvironmentStartupRefusedError):
        check_startup(operational.engine, DataOrigin.EXTERNAL_HISTORICAL)


def test_a_database_without_a_kind_refuses_every_service(pg_db: PgTestDatabase) -> None:
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, "0002")
        for origin in (DataOrigin.XM_DEMO, DataOrigin.SIMULATED):
            with pytest.raises(EnvironmentStartupRefusedError, match="sans type"):
                check_startup(engine, origin)


# --- journal durable des lectures (D6, migration à numéro provisoire) : sa garde propre -------------------------------
# Les deux cas de provenance XM du journal, déplacés ici sans changement depuis ``test_pg_durable_readings.py`` : ce
# fichier est dans la liste fermée de la garde des étiquettes (ADR 0034 § 5).


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


def test_a_simulation_base_refuses_an_xm_reading(db: PgTestDatabase) -> None:
    with pytest.raises(DBAPIError):
        publish(db, origin="XM_DEMO")
    assert seqs(db) == []


def test_an_operational_base_refuses_a_simulated_reading(pg_db: PgTestDatabase) -> None:
    with pg_db.child(kind=EnvironmentKind.OPERATIONAL) as operational:
        with pytest.raises(DBAPIError):
            publish(operational, origin="SIMULATED")
        assert publish(operational, origin="XM_DEMO") == 1


def test_the_readings_journal_is_exempt_only_because_its_own_guard_exists_and_refuses(pg_db: PgTestDatabase) -> None:
    """Une exemption de la garde de la 0003 ne vaut que si la garde propre est prouvée (précédent : 0011)."""
    assert "durable_readings" in r.ENVIRONMENT_EXEMPT
    assert "durable_readings" not in r.ENVIRONMENT_GUARDED
    with pg_db.engine.connect() as connection:
        triggers = connection.execute(
            text(
                "SELECT t.tgname, p.oid::regprocedure::text, t.tgenabled, t.tgtype "
                "FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid "
                "WHERE t.tgrelid = 'tia.durable_readings'::regclass AND NOT t.tgisinternal "
                "AND p.oid = 'tia.durable_readings_environment()'::regprocedure"
            )
        ).all()
    assert len(triggers) == 1
    ((name, function, enabled, kind),) = triggers
    assert (name, function, enabled) == ("durable_readings_environment", "tia.durable_readings_environment()", "O")
    row, before, insert = 1, 2, 4  # bits de pg_trigger.tgtype : par ligne, avant, à l'insertion
    assert kind & row and kind & before and kind & insert
    with pg_db.engine.connect() as connection:
        (check,) = connection.execute(
            text(
                "SELECT pg_get_constraintdef(oid) FROM pg_constraint WHERE conrelid = 'tia.durable_readings'::regclass "
                "AND contype = 'c' AND pg_get_constraintdef(oid) LIKE '%data_origin%'"
            )
        ).one()
    assert "'XM_DEMO'" in check and "'SIMULATED'" in check and "XM_REAL" not in check  # second verrou : XM_REAL
    with pg_db.child(kind=EnvironmentKind.OPERATIONAL) as operational:
        with pytest.raises(DBAPIError, match=r"provenance SIMULATED .* \(base OPERATIONAL\)"):
            publish(operational, origin="SIMULATED")
        with pytest.raises(DBAPIError, match=r"provenance XM_REAL .* \(base OPERATIONAL\)"):
            publish(operational, origin="XM_REAL")
        assert seqs(operational) == []
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as simulation:
        with pytest.raises(DBAPIError, match=r"provenance XM_DEMO .* \(base SIMULATION\)"):
            publish(simulation, origin="XM_DEMO")
        with pytest.raises(DBAPIError, match=r"provenance XM_REAL .* \(base SIMULATION\)"):
            publish(simulation, origin="XM_REAL")
        assert seqs(simulation) == []


# --- E2 (propriétaire, 22:56) : refus d'une provenance incompatible avec les vrais rôles applicatifs -----------------
# À l'insertion (par la fonction de publication et en direct) et à la modification, pour chaque rôle de service et pour
# le propriétaire du schéma ; jamais seulement l'administrateur.

INCOMPATIBLE: tuple[tuple[EnvironmentKind, str, str], ...] = (
    (EnvironmentKind.SIMULATION, "XM_DEMO", "SIMULATED"),
    (EnvironmentKind.OPERATIONAL, "SIMULATED", "XM_DEMO"),
)
INSUFFICIENT_PRIVILEGE = "42501"
CHECK_VIOLATION = "23514"
PUBLISHER = "tia_exec"


def _sqlstate(error: DBAPIError) -> str | None:
    return getattr(error.orig, "sqlstate", None)


def _readings(database: PgTestDatabase) -> list[tuple[int, str]]:
    with database.engine.connect() as connection:
        rows = connection.execute(
            text("SELECT reading_seq, data_origin FROM tia.durable_readings ORDER BY account_ref, reading_seq")
        )
        return [(int(seq), str(origin)) for seq, origin in rows]


def _insert_directly(engine: Engine, origin: str) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO tia.durable_readings (account_ref, reading_seq, identity_sha256, data_origin, "
                "pass_started_at, pass_ended_at, open_positions, resting_orders, deals_count, body) "
                "VALUES ('xm-demo-a', 99, :identity, :origin, :at, :at, 0, 0, 0, '{}'::jsonb)"
            ),
            {"identity": "b" * 64, "origin": origin, "at": datetime(2027, 3, 10, 9, 0, tzinfo=UTC)},
        )


@pytest.mark.parametrize(("kind", "wrong", "right"), INCOMPATIBLE, ids=["simulation", "operational"])
def test_e2_no_application_role_publishes_an_incompatible_origin(
    pg_db: PgTestDatabase, kind: EnvironmentKind, wrong: str, right: str
) -> None:
    """Le connecteur, seul à publier, est refusé par la garde de provenance ; tout autre rôle l'est par ses droits."""
    with pg_db.child(kind=kind) as base:
        for role in r.ALL_SERVICE_ROLES:
            with pytest.raises(DBAPIError) as refused:
                publish(base, origin=wrong, engine=base.as_role(role))
            if role == PUBLISHER:
                assert _sqlstate(refused.value) == CHECK_VIOLATION, role
                assert f"provenance {wrong} " in str(refused.value.orig), role
            else:
                assert _sqlstate(refused.value) == INSUFFICIENT_PRIVILEGE, role
        assert _readings(base) == []
        assert publish(base, origin=right, engine=base.as_role(PUBLISHER)) == 1  # le refus tenait à la provenance
        assert _readings(base) == [(1, right)]


@pytest.mark.parametrize(("kind", "wrong", "right"), INCOMPATIBLE, ids=["simulation", "operational"])
def test_e2_no_role_inserts_an_incompatible_origin_directly_not_even_the_owner(
    pg_db: PgTestDatabase, kind: EnvironmentKind, wrong: str, right: str
) -> None:
    with pg_db.child(kind=kind) as base:
        publish(base, origin=right)  # crée le compte du journal ; la ligne 99 ne heurte aucune clé
        for role in r.ALL_SERVICE_ROLES:
            with pytest.raises(DBAPIError) as refused:
                _insert_directly(base.as_role(role), wrong)
            assert _sqlstate(refused.value) == INSUFFICIENT_PRIVILEGE, role
        with pytest.raises(DBAPIError) as refused:
            _insert_directly(base.as_role(r.OWNER_ROLE), wrong)
        assert _sqlstate(refused.value) == CHECK_VIOLATION
        assert f"provenance {wrong} " in str(refused.value.orig)
        assert _readings(base) == [(1, right)]


@pytest.mark.parametrize(("kind", "wrong", "right"), INCOMPATIBLE, ids=["simulation", "operational"])
def test_e2_no_role_changes_the_origin_of_a_reading_not_even_the_owner_or_the_administrator(
    pg_db: PgTestDatabase, kind: EnvironmentKind, wrong: str, right: str
) -> None:
    with pg_db.child(kind=kind) as base:
        publish(base, origin=right)
        change = text("UPDATE tia.durable_readings SET data_origin = :origin")
        for role in (*r.ALL_SERVICE_ROLES, r.OWNER_ROLE):
            with pytest.raises(DBAPIError) as refused, base.as_role(role).begin() as connection:
                connection.execute(change, {"origin": wrong})
            assert _sqlstate(refused.value) == INSUFFICIENT_PRIVILEGE, role
        with pytest.raises(DBAPIError, match="ajout seul"), base.engine.begin() as connection:
            connection.execute(change, {"origin": wrong})
        assert _readings(base) == [(1, right)]


# --- journal des commandes (0018) : garde propre à la table, sous la fonction qui l'écrit -----------------------------


@pytest.mark.parametrize(("kind", "refused"), [(kind, refused) for kind, refused, _ in INCOMPATIBLE])
def test_a_command_transition_of_another_provenance_is_refused(
    pg_db: PgTestDatabase, kind: EnvironmentKind, refused: str
) -> None:
    """La fonction choisit l'étiquette d'après le type de la base ; la table refuse toute autre valeur, même écrite en
    direct par l'administrateur."""
    insert = text(
        "INSERT INTO tia.command_transitions (transition_id, command_id, seq, account_ref, before_status, "
        "after_status, reason, noted_at, process_id, generation, data_origin) VALUES (gen_random_uuid(), "
        "gen_random_uuid(), 1, 'sim-x', 'PENDING', 'CANCELLED', 'x', :at, gen_random_uuid(), 1, :origin)"
    )
    with pg_db.child(kind=kind) as database:
        for origin in (refused, "XM_REAL", "EXTERNAL_HISTORICAL"):
            with (
                pytest.raises(DBAPIError, match=rf"provenance {origin} .* \(base {kind.value}\)") as raised,
                database.engine.begin() as connection,
            ):
                connection.execute(insert, {"at": NOW, "origin": origin})
            assert _sqlstate(raised.value) == CHECK_VIOLATION
