"""Quarantaine persistante des sources (migration 0011, numéro provisoire ; proposition
``docs/reports/2026-12-08-chantier-3-proposition-0011.md``), sur des bases jetables.

Cas : refus de la table (messages sans contenu) ; ajout seul ; visibilité posée à la validation sous la barrière des
sources ; garde d'environnement propre à la table ; matrice de droits (N1 à N14 de la proposition) et identité du rôle
``tia_sources`` sur base neuve, migrée et re-migrée ; descente refusée sur un historique.

Aucune exécution sans créneau PostgreSQL accordé par la coordination.
"""

from __future__ import annotations

import importlib.util
import json
import threading
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from tests.pg_support import PgTestDatabase, service_roles
from tests.source_item_cases import FIELD_CASES
from traderia.core.contracts.sources import SourceItem
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db import migrate
from traderia.storage.db import roles as r

pytestmark = pytest.mark.integration

WRITER = r.SOURCES_SERVICE_ROLE
FENCE = {"c": r.SOURCES_COMMIT_FENCE[0], "k": r.SOURCES_COMMIT_FENCE[1]}
# Marqueurs de contenu : aucun message d'erreur ne doit les citer.
MARKED_TITLE = "TITLE-MARKER-7f3a"
MARKED_BODY = "BODY-MARKER-91c2"
MARKED_URL = "https://example.invalid/URL-MARKER-55d0"
MARKERS = (MARKED_TITLE, MARKED_BODY, MARKED_URL)
TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
OTHER_SERVICES = tuple(role for role in service_roles() if role not in (WRITER, *r.SOURCES_READERS))

INSERT = text(
    "INSERT INTO tia.source_items (item_id, chain_id, source_id, kind, data_origin, acquisition, availability_basis, "
    "fetched_at, published_at, available_at, revision, supersedes, vintage, external_ref, title, body, url, symbols, "
    "language, content_sha256, rights) VALUES (:item_id, :chain_id, :source_id, :kind, :data_origin, :acquisition, "
    ":availability_basis, now() - interval '1 minute' + :fetched_shift, NULL, "
    "now() - interval '1 minute' + :available_shift, :revision, :supersedes, :vintage, :external_ref, "
    ":title, :body, :url, CAST(:symbols AS text[]), :language, :content_sha256, CAST(:rights AS jsonb))"
)
RIGHTS = {"storage": True, "automated_collection": True, "evidence": "art. 2", "reviewed_on": "2026-12-08"}


def _migration() -> ModuleType:
    path = Path(migrate.__file__).parent / "migrations" / "versions" / "0011_source_quarantine.py"
    spec = importlib.util.spec_from_file_location("migration_0011", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def item(**over: Any) -> dict[str, Any]:
    """Contenu valide d'une révision 1 (collecte LIVE, base OBSERVED_FETCH, disponible à la collecte)."""
    item_id = uuid.uuid4()
    row: dict[str, Any] = {
        "item_id": item_id,
        "chain_id": item_id,
        "source_id": "sec-edgar",
        "kind": "OFFICIAL",
        "data_origin": "EXTERNAL_HISTORICAL",
        "acquisition": "LIVE",
        "availability_basis": "OBSERVED_FETCH",
        "fetched_shift": timedelta(0),
        "available_shift": timedelta(0),
        "revision": 1,
        "supersedes": None,
        "vintage": None,
        "external_ref": "ref-" + uuid.uuid4().hex[:12],
        "title": MARKED_TITLE,
        "body": MARKED_BODY,
        "url": MARKED_URL,
        "symbols": [],
        "language": "en",
        "rights": json.dumps(RIGHTS),
    }
    row.update(over)
    row["symbols"] = list(row["symbols"])
    row.setdefault("content_sha256", SourceItem.digest(row["title"], row["body"] or ""))
    return row


def successor(previous: dict[str, Any], **over: Any) -> dict[str, Any]:
    kept = ("chain_id", "source_id", "kind", "data_origin", "acquisition", "availability_basis", "external_ref")
    fields: dict[str, Any] = {name: previous[name] for name in kept}
    fields |= {
        "revision": previous["revision"] + 1,
        "supersedes": previous["item_id"],
        "body": f"{MARKED_BODY} v{previous['revision'] + 1}",
    }
    return item(**(fields | over))


def add(engine: Engine, row: dict[str, Any]) -> None:
    with engine.begin() as connection:
        connection.execute(INSERT, row)


def count(engine: Engine, table: str) -> int:
    with engine.connect() as connection:
        return int(connection.execute(text(f"SELECT count(*) FROM tia.{table}")).scalar_one())  # noqa: S608 - constante


def mark_of(engine: Engine, item_id: uuid.UUID) -> Any:
    with engine.connect() as connection:
        return connection.execute(
            text("SELECT recorded_at, visible_from FROM tia.source_item_visibility WHERE item_id = :i"), {"i": item_id}
        ).one_or_none()


def refused(engine: Engine, row: dict[str, Any]) -> str:
    """Insère une ligne refusée ; rend le message de la base, vérifié sans contenu."""
    with pytest.raises(DBAPIError) as caught, engine.begin() as connection:
        connection.execute(INSERT, row)
    message = str(caught.value.orig)
    assert not [marker for marker in MARKERS if marker in message], message
    return message


def in_thread(target: Callable[[], None]) -> tuple[threading.Thread, list[BaseException]]:
    errors: list[BaseException] = []

    def run() -> None:
        try:
            target()
        except BaseException as error:  # transmis au fil principal et vérifié par le test
            errors.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    return thread, errors


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child() as child:
        yield child


@pytest.fixture
def writer(db: PgTestDatabase) -> Engine:
    return db.as_role(WRITER)


# --- refus de la table ------------------------------------------------------------------------------------------------


def test_a_valid_item_and_its_successor_are_accepted_and_marked(writer: Engine, db: PgTestDatabase) -> None:
    first = item()
    add(writer, first)
    second = successor(first)
    add(writer, second)
    reader = db.as_role("tia_agent")
    assert count(reader, "source_items") == 2
    assert mark_of(reader, first["item_id"]) is not None
    assert mark_of(reader, second["item_id"]) is not None


DOWNLOAD = {"acquisition": "HISTORICAL_DOWNLOAD", "availability_basis": "PROVIDER_CLAIM"}


@pytest.mark.parametrize(
    ("rule", "over"),
    [
        ("rights", {"rights": json.dumps({**RIGHTS, "storage": False})}),
        ("rights", {"rights": json.dumps({**RIGHTS, "storage": "true"})}),
        ("rights", {"rights": json.dumps({**RIGHTS, "automated_collection": None})}),
        ("rights", {"rights": json.dumps([RIGHTS])}),
        ("rights_evidence", {"rights": json.dumps({**RIGHTS, "evidence": " "})}),
        ("rights_evidence", {"rights": json.dumps({**RIGHTS, "reviewed_on": None})}),
        ("required", {"body": None}),
        ("kind", {"kind": "RUMOUR"}),
        ("simulated", {"data_origin": "SIMULATED"}),
        ("live_observed", {"availability_basis": "PROVIDER_CLAIM"}),
        ("live_observed", {"available_shift": timedelta(seconds=-1)}),
        ("available_by_fetch", {**DOWNLOAD, "available_shift": timedelta(seconds=1)}),
        ("download_not_observed", {"acquisition": "HISTORICAL_DOWNLOAD"}),
        ("vintage", {**DOWNLOAD, "availability_basis": "OFFICIAL_VINTAGE"}),
        ("recorded_after_fetch", {"fetched_shift": timedelta(hours=1), "available_shift": timedelta(hours=1)}),
        ("chain_start", {"chain_id": uuid.uuid4()}),
        ("symbols", {"symbols": [None]}),
        ("source_id", {"source_id": "ab\n"}),  # le contrat retire les espaces, la table refuse la valeur brute
        ("url", {"url": " " + MARKED_URL}),
    ],
)
def test_the_table_refuses_what_the_contract_refuses(
    db: PgTestDatabase, writer: Engine, rule: str, over: dict[str, Any]
) -> None:
    assert f"règle {rule} refusée" in refused(writer, item(**over))  # le déclencheur, pas la contrainte
    assert count(db.engine, "source_items") == 0


def test_the_table_and_the_contract_draw_the_same_boundaries(db: PgTestDatabase, writer: Engine) -> None:
    """Mêmes cas que le test hors ligne du contrat (``tests.source_item_cases``), une seule base pour tous."""
    mismatches = []
    for case in FIELD_CASES:
        row = item(**{case.field: case.value})
        try:
            add(writer, row)
            got = "accepted"
        except DBAPIError as error:
            got = str(error.orig)
        expected = "accepted" if case.rule is None else f"règle {case.rule} refusée"
        if expected not in got:
            mismatches.append((case.name, expected, got[:200]))
    assert mismatches == []
    assert count(db.engine, "source_items") == sum(case.rule is None for case in FIELD_CASES)


def test_the_succession_rules_are_enforced_without_quoting_the_content(db: PgTestDatabase, writer: Engine) -> None:
    first = item()
    add(writer, first)
    assert "inconnue" in refused(writer, successor(first, supersedes=uuid.uuid4()))
    assert "même source" in refused(writer, successor(first, source_id="cftc-cot"))
    assert "même source" in refused(writer, successor(first, kind="NEWS"))
    assert "référence" in refused(writer, successor(first, external_ref="ref-other"))
    simulated = {"data_origin": "SIMULATED", "acquisition": "SIMULATED"}  # base SIMULATION : admis hors chaîne
    assert "garde la provenance" in refused(writer, successor(first, **simulated))
    assert "se suivent" in refused(writer, successor(first, revision=3))
    assert "chaîne" in refused(writer, successor(first, chain_id=uuid.uuid4()))
    refused(writer, item(external_ref=first["external_ref"]))  # seconde chaîne pour la même référence
    refused(writer, successor(first, external_ref=None))  # révision sans référence
    second = successor(first)
    add(writer, second)
    refused(writer, successor(first, item_id=uuid.uuid4()))  # branche : la révision 1 a déjà un successeur
    assert count(db.engine, "source_items") == 2


def test_recorded_at_is_the_database_clock(writer: Engine) -> None:
    row = item()
    with writer.begin() as connection:
        connection.execute(INSERT, row)
        recorded, now = connection.execute(
            text("SELECT recorded_at, clock_timestamp() FROM tia.source_items WHERE item_id = :i"),
            {"i": row["item_id"]},
        ).one()
    assert recorded <= now


# --- ajout seul (N3, N4) ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("table", r.SOURCE_TABLES)
def test_nothing_changes_once_written(db: PgTestDatabase, writer: Engine, table: str) -> None:
    add(writer, item())
    changes = (
        f"UPDATE tia.{table} SET recorded_at = recorded_at",  # noqa: S608 - constante de roles
        f"DELETE FROM tia.{table}",  # noqa: S608 - constante de roles
        f"TRUNCATE tia.{table} CASCADE",
    )
    for role in (WRITER, r.OWNER_ROLE):  # droit absent pour l'écrivain ; déclencheur pour le propriétaire
        for change in changes:
            with pytest.raises(DBAPIError), db.as_role(role).begin() as connection:
                connection.execute(text(change))
    assert count(db.engine, table) == 1


# --- visibilité après validation (N7) --------------------------------------------------------------------------------


def test_marks_are_stamped_at_commit(db: PgTestDatabase, writer: Engine) -> None:
    row = item()
    reader = db.as_role("tia_agent")
    with writer.connect() as connection, connection.begin():
        connection.execute(INSERT, row)
        connection.execute(text("SELECT pg_sleep(1.5)"))
        assert mark_of(reader, row["item_id"]) is None  # autre session : rien avant la validation
    mark = mark_of(reader, row["item_id"])
    assert mark is not None
    recorded_at, visible_from = mark
    assert visible_from - recorded_at >= timedelta(seconds=1.5)


def test_a_rolled_back_transaction_leaves_neither_item_nor_mark(db: PgTestDatabase, writer: Engine) -> None:
    with writer.connect() as connection:
        transaction = connection.begin()
        connection.execute(INSERT, item())
        transaction.rollback()
    assert count(db.engine, "source_items") == 0
    assert count(db.engine, "source_item_visibility") == 0


def test_marks_are_written_by_the_database_only(db: PgTestDatabase, writer: Engine) -> None:
    row = item()
    add(writer, row)
    direct = text(
        "INSERT INTO tia.source_item_visibility (item_id, recorded_at, visible_from) VALUES (:i, now(), now())"
    )
    other = item()
    for role in (WRITER, *r.SOURCES_READERS, *OTHER_SERVICES):
        with pytest.raises(DBAPIError, match="permission denied"), db.as_role(role).begin() as connection:
            connection.execute(direct, {"i": other["item_id"]})
    with pytest.raises(DBAPIError, match="mark_source_visible seulement"), db.as_role(r.OWNER_ROLE).begin() as c:
        c.execute(direct, {"i": row["item_id"]})
    with db.engine.connect() as connection:
        functions = connection.execute(
            text(
                "SELECT p.proname, p.prosecdef, p.proconfig FROM pg_proc AS p "
                "JOIN pg_namespace AS n ON n.oid = p.pronamespace "
                "WHERE n.nspname = 'tia' AND p.oid::regprocedure::text = ANY(:sigs)"
            ),
            {"sigs": [f"tia.{s}" for s in r.SOURCES_TRIGGER_FUNCTIONS]},
        ).all()
    assert len(functions) == len(r.SOURCES_TRIGGER_FUNCTIONS)
    for name, definer, config in functions:
        assert f"search_path={r.SOURCES_FUNCTION_SEARCH_PATH}" in config, name
        assert definer == (name == "mark_source_visible"), name
    mark_config = next(config for name, _, config in functions if name == "mark_source_visible")
    assert f"lock_timeout={r.SOURCES_FENCE_LOCK_TIMEOUT}" in mark_config


def test_a_stuck_fence_makes_the_writer_abort_its_whole_transaction(db: PgTestDatabase, writer: Engine) -> None:
    held = threading.Event()

    def hold() -> None:
        with db.as_role("tia_ui").connect() as connection, connection.begin():
            connection.execute(text("SELECT pg_advisory_xact_lock(:c, :k)"), FENCE)
            held.set()
            connection.execute(text("SELECT pg_sleep(7)"))

    holder, errors = in_thread(hold)
    assert held.wait(5)
    with pytest.raises(DBAPIError) as caught:
        add(writer, item())
    assert getattr(caught.value.orig, "sqlstate", None) == "55P03"  # lock_not_available
    holder.join()
    assert not errors
    assert count(db.engine, "source_items") == 0


# --- environnement ---------------------------------------------------------------------------------------------------


def test_an_operational_database_refuses_simulated_content(pg_db: PgTestDatabase) -> None:
    simulated = {"data_origin": "SIMULATED", "acquisition": "SIMULATED", "availability_basis": "PROVIDER_CLAIM"}
    with pg_db.child(kind=EnvironmentKind.OPERATIONAL) as operational:
        engine = operational.as_role(WRITER)
        assert "OPERATIONAL" in refused(engine, item(**simulated))
        add(engine, item())  # EXTERNAL_HISTORICAL accepté
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as simulation:
        engine = simulation.as_role(WRITER)
        add(engine, item(**simulated))
        add(engine, item())


# --- matrice de droits (N1 à N14) ------------------------------------------------------------------------------------


def _expected(table: str, role: str, privilege: str) -> bool:
    return role in r.SOURCES_TABLE_GRANTS.get(table, {}).get(privilege, ())


def test_table_privileges_match_the_roles_module(db: PgTestDatabase) -> None:
    mismatches = []
    with db.engine.connect() as connection:
        for table in r.SOURCE_TABLES:
            for role in (*service_roles(), "public"):
                for privilege in TABLE_PRIVILEGES:
                    granted = connection.execute(
                        text("SELECT has_table_privilege(:role, :t, :p)"),
                        {"role": role, "t": f"tia.{table}", "p": privilege},
                    ).scalar_one()
                    if granted != _expected(table, role, privilege):
                        mismatches.append((role, table, privilege, granted))
    assert mismatches == []


def test_no_role_can_execute_a_trigger_function(db: PgTestDatabase) -> None:
    with db.engine.connect() as connection:
        allowed = [
            (role, signature)
            for role in (*service_roles(), "public")
            for signature in r.SOURCES_TRIGGER_FUNCTIONS
            if connection.execute(
                text("SELECT has_function_privilege(:role, :f, 'EXECUTE')"), {"role": role, "f": f"tia.{signature}"}
            ).scalar_one()
        ]
    assert allowed == []


def test_the_writer_reads_every_column_but_the_content(db: PgTestDatabase) -> None:
    with db.engine.connect() as connection:
        columns = set(
            connection.execute(
                text(
                    "SELECT column_name FROM information_schema.columns "
                    "WHERE table_schema = 'tia' AND table_name = 'source_items'"
                )
            ).scalars()
        )
        readable = {
            column
            for column in columns
            if connection.execute(
                text("SELECT has_column_privilege(:role, 'tia.source_items', :c, 'SELECT')"),
                {"role": WRITER, "c": column},
            ).scalar_one()
        }
    assert columns == {*r.SOURCES_WRITER_COLUMNS, *r.SOURCE_CONTENT_COLUMNS}
    assert readable == set(r.SOURCES_WRITER_COLUMNS)


def test_readers_read_and_others_are_refused(db: PgTestDatabase, writer: Engine) -> None:
    add(writer, item())
    for role in r.SOURCES_READERS:
        assert count(db.as_role(role), "source_items") == 1
        with pytest.raises(DBAPIError, match="permission denied"), db.as_role(role).begin() as connection:
            connection.execute(INSERT, item())
    for role in OTHER_SERVICES:
        for table in r.SOURCE_TABLES:
            with pytest.raises(DBAPIError, match="permission denied"):
                count(db.as_role(role), table)
        with pytest.raises(DBAPIError, match="permission denied"), db.as_role(role).begin() as connection:
            connection.execute(INSERT, item())
    with pytest.raises(DBAPIError, match="permission denied"):
        count(writer, "source_item_visibility")


def _sources_role_snapshot(engine: Engine) -> dict[str, Any]:
    """Droits effectifs de ``tia_sources`` : tables, fonctions appelables au-delà de PUBLIC, réglages, attributs."""
    with engine.connect() as connection:
        tables = connection.execute(
            text(
                "SELECT n.nspname || '.' || c.relname || ':' || p.priv FROM pg_class AS c "
                "JOIN pg_namespace AS n ON n.oid = c.relnamespace "
                "CROSS JOIN unnest(CAST(:privileges AS text[])) AS p(priv) "
                "WHERE n.nspname IN ('tia', 'lab') AND c.relkind IN ('r', 'p', 'v', 'm') "
                "AND has_table_privilege(:role, c.oid, p.priv) ORDER BY 1"
            ),
            {"role": WRITER, "privileges": list(TABLE_PRIVILEGES)},
        ).scalars()
        functions = connection.execute(
            text(
                "SELECT p.oid::regprocedure::text FROM pg_proc AS p JOIN pg_namespace AS n ON n.oid = p.pronamespace "
                "WHERE n.nspname IN ('tia', 'lab') AND has_function_privilege(:role, p.oid, 'EXECUTE') "
                "AND NOT has_function_privilege('public', p.oid, 'EXECUTE') ORDER BY 1"
            ),
            {"role": WRITER},
        ).scalars()
        definers = connection.execute(
            text(
                "SELECT p.oid::regprocedure::text FROM pg_proc AS p JOIN pg_namespace AS n ON n.oid = p.pronamespace "
                "WHERE n.nspname IN ('tia', 'lab') AND p.prosecdef AND has_function_privilege(:role, p.oid, 'EXECUTE') "
                "ORDER BY 1"
            ),
            {"role": WRITER},
        ).scalars()
        schemas = connection.execute(
            text(
                "SELECT has_schema_privilege(:role, 'tia', 'USAGE'), has_schema_privilege(:role, 'tia', 'CREATE'), "
                "has_schema_privilege(:role, 'lab', 'USAGE'), has_schema_privilege(:role, 'lab', 'CREATE')"
            ),
            {"role": WRITER},
        ).one()
        settings = connection.execute(
            text(
                "SELECT s.setconfig FROM pg_db_role_setting AS s JOIN pg_roles AS o ON o.oid = s.setrole "
                "JOIN pg_database AS d ON d.oid = s.setdatabase "
                "WHERE o.rolname = :role AND d.datname = current_database()"
            ),
            {"role": WRITER},
        ).scalar_one_or_none()
        attributes = connection.execute(
            text(
                "SELECT rolsuper, rolcreaterole, rolcreatedb, rolreplication, rolbypassrls "  # LOGIN : exploitation
                "FROM pg_roles WHERE rolname = :role"
            ),
            {"role": WRITER},
        ).one()
        members = connection.execute(
            text(
                "SELECT g.rolname || '>' || u.rolname FROM pg_auth_members AS m JOIN pg_roles AS g ON g.oid = m.roleid "
                "JOIN pg_roles AS u ON u.oid = m.member WHERE :role IN (u.rolname, g.rolname) ORDER BY 1"
            ),
            {"role": WRITER},
        ).scalars()
        return {
            "tables": list(tables),
            "functions": list(functions),
            "definers": list(definers),
            "schemas": tuple(schemas),
            "settings": sorted(settings or []),
            "attributes": tuple(attributes),
            "members": list(members),
        }


def test_the_sources_role_is_the_same_on_a_fresh_a_migrated_and_a_re_migrated_database(pg_db: PgTestDatabase) -> None:
    """N9 à N13 et identité : base neuve (tête d'un trait), base migrée (0009 puis 0011), base redescendue puis
    remontée. Montées et descentes épinglées : ``0009`` et ``0011``, jamais la tête implicite."""
    with pg_db.scratch() as fresh:
        migrate.upgrade(fresh, "0011", environment_kind=EnvironmentKind.OPERATIONAL)
        reference = _sources_role_snapshot(fresh)
    with pg_db.scratch() as migrated:
        migrate.upgrade(migrated, "0009", environment_kind=EnvironmentKind.OPERATIONAL)
        migrate.upgrade(migrated, "0011")
        assert _sources_role_snapshot(migrated) == reference
        migrate.downgrade(migrated, "0009")
        migrate.upgrade(migrated, "0011")
        assert _sources_role_snapshot(migrated) == reference
    assert reference["tables"] == ["tia.environment:SELECT", "tia.source_items:INSERT"]
    assert reference["functions"] == ["tia.environment_kind()"]
    assert reference["definers"] == []  # aucune fonction SECURITY DEFINER appelable, du courtier ou d'ailleurs
    assert reference["schemas"] == (True, False, False, False)
    assert reference["attributes"] == (False,) * 5
    assert reference["members"] == []
    assert reference["settings"] == sorted(f"{k}={v}" for k, v in r.SOURCES_ROLE_TIMEOUTS.items())


def _attributes(connection: Connection, role: str) -> tuple[bool, ...]:
    return tuple(
        connection.execute(
            text(
                "SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
                "FROM pg_roles WHERE rolname = :role"
            ),
            {"role": role},
        ).one()
    )


def test_the_role_setup_creates_corrects_or_refuses_without_touching_a_real_role(db: PgTestDatabase) -> None:
    """Rôles jetables au nom aléatoire, créés puis annulés dans une transaction jamais validée : même un arrêt brutal
    ne laisse rien dans la grappe. Aucun rôle ``tia_*`` n'est modifié."""
    role_setup: Callable[[str], str] = _migration()._role_setup
    role, other = (f"traderia_test_role_{uuid.uuid4().hex[:10]}" for _ in range(2))
    setup = text(role_setup(role))

    @contextmanager
    def scenario(*statements: str) -> Iterator[Connection]:
        with db.engine.connect() as connection:
            transaction = connection.begin()
            try:
                for statement in statements:
                    connection.execute(text(statement))
                yield connection
            finally:
                transaction.rollback()

    with scenario() as connection:  # rôle absent : créé sans connexion
        connection.execute(setup)
        assert _attributes(connection, role) == (False,) * 6
    with scenario(f"CREATE ROLE {role} LOGIN") as connection:  # service déployé : sa connexion reste ouverte
        connection.execute(setup)
        assert _attributes(connection, role) == (True, *(False,) * 5)
    wrong = "LOGIN SUPERUSER CREATEDB CREATEROLE REPLICATION BYPASSRLS"
    with scenario(f"CREATE ROLE {role} {wrong}") as connection:
        connection.execute(setup)
        assert _attributes(connection, role) == (True, *(False,) * 5)
    for granted, member in ((other, role), (role, other)):
        statements = (f"CREATE ROLE {role}", f"CREATE ROLE {other}", f"GRANT {granted} TO {member}")
        with scenario(*statements) as connection, pytest.raises(DBAPIError, match="appartenance inattendue"):
            connection.execute(setup)
    with db.engine.connect() as connection:
        left = connection.execute(
            text("SELECT count(*) FROM pg_roles WHERE rolname IN (:a, :b)"), {"a": role, "b": other}
        ).scalar_one()
    assert left == 0


# --- migration --------------------------------------------------------------------------------------------------------


def test_0011_goes_up_down_and_up(pg_db: PgTestDatabase) -> None:
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, "0011", environment_kind=EnvironmentKind.SIMULATION)
        assert migrate.current_revision(engine) == "0011"
        migrate.downgrade(engine, "0009")
        with engine.connect() as connection:
            left = connection.execute(
                text("SELECT count(*) FROM pg_tables WHERE schemaname = 'tia' AND tablename LIKE 'source_item%'")
            ).scalar_one()
            functions = connection.execute(
                text(
                    "SELECT count(*) FROM pg_proc AS p JOIN pg_namespace AS n ON n.oid = p.pronamespace "
                    "WHERE n.nspname = 'tia' AND p.proname = ANY(:names)"
                ),
                {"names": [s.split("(", 1)[0] for s in r.SOURCES_TRIGGER_FUNCTIONS]},
            ).scalar_one()
            usage = connection.execute(
                text("SELECT has_schema_privilege(:role, 'tia', 'USAGE')"), {"role": WRITER}
            ).scalar_one()
        assert left == 0 and functions == 0 and not usage
        migrate.upgrade(engine, "0011")
        assert migrate.current_revision(engine) == "0011"


def test_0011_refuses_to_go_down_over_any_item(pg_db: PgTestDatabase) -> None:
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, "0011", environment_kind=EnvironmentKind.SIMULATION)
        with engine.begin() as connection:
            connection.execute(text(f"SET LOCAL ROLE {WRITER}"))
            connection.execute(INSERT, item())
        with pytest.raises(DBAPIError, match="descente de la 0011"):
            migrate.downgrade(engine, "0009")
        assert migrate.current_revision(engine) == "0011"
