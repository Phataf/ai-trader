"""Registre des autorisations de dépense et identité de l'installation (ADR 0041 révisée, N7-2 ; migration au numéro
provisoire, lu dans le module), sur des bases jetables seulement.

Cas : hypothèse H-SPEND-1 (identifiant système lisible sous les rôles réels, sans superutilisateur) ; ``tia_models`` et
``tia_ui`` ne peuvent ni écrire ni exécuter ; écriture par les fonctions seules ; règles d'inscription revérifiées par
la base, messages sans valeur ; ajout seul ; inscriptions concurrentes sérialisées ; matrice de droits ; garde qui
annule la migration sur un droit survivant ; montée, descente et remontée ; descente refusée sur un historique.

Aucune exécution sur le poste (horloge de WSL2) : la preuve vient de la CI.
"""

from __future__ import annotations

import importlib.util
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from tests.pg_support import PgTestDatabase, service_roles
from tests.spend_authorization_support import EphemeralSigner, EphemeralVerifier, payload, revocation
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db import migrate
from traderia.storage.db import roles as r

pytestmark = pytest.mark.integration

VERSIONS = Path(migrate.__file__).parent / "migrations" / "versions"


def _migration() -> ModuleType:
    (path,) = VERSIONS.glob("*_ai_spend_register.py")
    spec = importlib.util.spec_from_file_location("migration_ai_spend_register", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


MIGRATION = _migration()
REVISION: str = MIGRATION.revision
PREVIOUS: str = MIGRATION.down_revision
WRITER = r.SPEND_WRITER
DEFAULTS = f"ALTER DEFAULT PRIVILEGES FOR ROLE {r.OWNER_ROLE} IN SCHEMA tia GRANT"
TABLE_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER")
OUTSIDERS = tuple(role for role in (*service_roles(), "tia_ui") if role not in (*r.SPEND_READERS, WRITER))
RECEIVED = datetime(2027, 3, 10, 8, 0, tzinfo=UTC)
NOTE_MARKER = "NOTE-MARKER-4b1e"

INSCRIBE = text(
    "SELECT tia.ai_spend_inscribe(:kind, :key_id, :document_id, :raw, :recorded_at, :deployment_id, :sequence, "
    ":issued_at, :valid_until, :revoked_document_id, :revoked_key_id)"
)
CREATE_IDENTITY = text("SELECT tia.ai_spend_create_identity(:deployment_id)")

SIGNER = EphemeralSigner()
OWNER = EphemeralSigner("owner-2026")
VERIFIER = EphemeralVerifier({SIGNER.key_id: SIGNER.public, OWNER.key_id: OWNER.public})


def authorization(deployment: uuid.UUID, sequence: int = 1, at: datetime = RECEIVED, **over: Any) -> dict[str, Any]:
    """Arguments d'inscription d'une autorisation signée par une clé éphémère, vérifiée comme le fera la CLI."""
    raw = SIGNER.sign(payload(deployment_id=deployment, sequence=sequence, document_id=uuid.uuid4(), note=NOTE_MARKER))
    document = VERIFIER.verify(raw).payload
    fields = {
        "kind": "AUTHORIZATION",
        "key_id": SIGNER.key_id,
        "document_id": document.document_id,
        "raw": raw,
        "recorded_at": at,
        "deployment_id": deployment,
        "sequence": sequence,
        "issued_at": document.issued_at,
        "valid_until": document.valid_until,
        "revoked_document_id": None,
        "revoked_key_id": None,
    }
    return fields | over


def revoking(at: datetime = RECEIVED, **target: Any) -> dict[str, Any]:
    raw = OWNER.sign_revocation(revocation(at, **target))
    document = VERIFIER.verify_revocation(raw).payload
    return {
        "kind": "REVOCATION",
        "key_id": OWNER.key_id,
        "document_id": document.document_id,
        "raw": raw,
        "recorded_at": at,
        "deployment_id": None,
        "sequence": None,
        "issued_at": None,
        "valid_until": None,
        "revoked_document_id": document.revoked_document_id,
        "revoked_key_id": document.revoked_key_id,
    }


def call(engine: Engine, statement: Any, params: dict[str, Any]) -> Any:
    with engine.begin() as connection:
        return connection.execute(statement, params).scalar()


def refused(engine: Engine, params: dict[str, Any]) -> str:
    with pytest.raises(DBAPIError) as caught:
        call(engine, INSCRIBE, params)
    message = str(caught.value.orig)
    assert NOTE_MARKER not in message and str(params["document_id"]) not in message
    return message


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    """Base jetable neuve à chaque essai : le registre est en ajout seul."""
    with pg_db.child(EnvironmentKind.SIMULATION) as child:
        yield child


@pytest.fixture
def deployment(db: PgTestDatabase) -> uuid.UUID:
    deployment_id = uuid.uuid4()
    call(db.as_role(WRITER), CREATE_IDENTITY, {"deployment_id": deployment_id})
    return deployment_id


# --- H-SPEND-1 : identifiant système lisible sans superutilisateur ---------------------------------------------------


def test_h_spend_1_the_system_identifier_is_read_under_the_real_roles(
    db: PgTestDatabase, deployment: uuid.UUID
) -> None:
    """La CI se connecte en superutilisateur : la lecture se fait sous ``SET ROLE`` du rôle réel."""
    live = (
        "SELECT s.system_identifier::text, d.oid FROM pg_control_system() s, pg_database d "
        "WHERE d.datname = current_database()"
    )
    with db.as_role(r.MODEL_SERVICE_ROLE).connect() as connection:
        assert (
            connection.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")).scalar_one() is False
        )
        server_id, oid = connection.execute(text(live)).one()
        stored = connection.execute(
            text(
                "SELECT deployment_id, server_id, database_oid FROM tia.deployment_identity ORDER BY rank DESC LIMIT 1"
            )
        ).one()
    assert stored == (deployment, server_id, oid)  # écrite par la fonction, sous tia_owner


# --- droits -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", [r.MODEL_SERVICE_ROLE, "tia_ui"])
def test_the_gateway_and_the_interface_can_neither_write_nor_execute(
    db: PgTestDatabase, deployment: uuid.UUID, role: str
) -> None:
    engine = db.as_role(role)
    for statement, params in (
        (INSCRIBE, authorization(deployment)),
        (CREATE_IDENTITY, {"deployment_id": uuid.uuid4()}),
        (
            text("INSERT INTO tia.deployment_identity (deployment_id, server_id, database_oid) VALUES (:d, '1', 1)"),
            {"d": uuid.uuid4()},
        ),
        (text("DELETE FROM tia.deployment_identity"), {}),
        (text("UPDATE tia.ai_spend_register SET key_id = key_id"), {}),
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            call(engine, statement, params)


def test_the_writer_writes_through_the_functions_only(db: PgTestDatabase, deployment: uuid.UUID) -> None:
    writer = db.as_role(WRITER)
    assert call(writer, INSCRIBE, authorization(deployment)) >= 1
    with pytest.raises(DBAPIError, match="permission denied"):
        call(writer, text("INSERT INTO tia.ai_spend_register (kind) VALUES ('REVOCATION')"), {})


def _expected(table: str, role: str, privilege: str) -> bool:
    del table
    return privilege == "SELECT" and role in r.SPEND_READERS


def test_table_and_function_privileges_match_the_roles_module(db: PgTestDatabase) -> None:
    with db.engine.connect() as connection:
        for table in r.SPEND_TABLES:
            for role in (*service_roles(), "tia_ui"):
                for privilege in TABLE_PRIVILEGES:
                    held = connection.execute(
                        text("SELECT has_table_privilege(:role, :rel, :priv)"),
                        {"role": role, "rel": f"tia.{table}", "priv": privilege},
                    ).scalar_one()
                    assert held is _expected(table, role, privilege), (role, privilege, table)
        for signature, allowed in r.SPEND_FUNCTION_GRANTS.items():
            for role in (*service_roles(), "tia_ui"):
                held = connection.execute(
                    text("SELECT has_function_privilege(:role, :fn, 'EXECUTE')"),
                    {"role": role, "fn": f"tia.{signature}"},
                ).scalar_one()
                assert held is (role in allowed), (role, signature)
            public = connection.execute(
                text(
                    "SELECT p.proacl IS NULL OR EXISTS (SELECT 1 FROM aclexplode(p.proacl) a WHERE a.grantee = 0) "
                    "FROM pg_proc p WHERE p.oid = CAST(:fn AS regprocedure)"
                ),
                {"fn": f"tia.{signature}"},
            ).scalar_one()
            assert public is False, signature


def test_outsiders_cannot_even_read(db: PgTestDatabase, deployment: uuid.UUID) -> None:
    del deployment
    for role in OUTSIDERS:
        with pytest.raises(DBAPIError, match="permission denied"), db.as_role(role).connect() as connection:
            connection.execute(text("SELECT count(*) FROM tia.ai_spend_register"))


# --- règles d'inscription -------------------------------------------------------------------------------------------


def test_a_valid_chain_is_inscribed_in_order(db: PgTestDatabase, deployment: uuid.UUID) -> None:
    writer = db.as_role(WRITER)
    first = call(writer, INSCRIBE, authorization(deployment, 1))
    second = call(writer, INSCRIBE, authorization(deployment, 2, at=RECEIVED + timedelta(hours=1)))
    assert second > first


@pytest.mark.parametrize("sequence", [1, 2])
def test_a_replayed_or_lower_sequence_is_refused(db: PgTestDatabase, deployment: uuid.UUID, sequence: int) -> None:
    writer = db.as_role(WRITER)
    call(writer, INSCRIBE, authorization(deployment, 2))
    assert "séquence" in refused(writer, authorization(deployment, sequence))


def test_the_same_document_is_never_inscribed_twice(db: PgTestDatabase, deployment: uuid.UUID) -> None:
    writer = db.as_role(WRITER)
    fields = authorization(deployment)
    call(writer, INSCRIBE, fields)
    assert "déjà inscrit" in refused(writer, fields | {"sequence": 2})


def test_a_first_authorization_lasts_seven_days_at_most(db: PgTestDatabase, deployment: uuid.UUID) -> None:
    fields = authorization(deployment)
    message = refused(db.as_role(WRITER), fields | {"valid_until": fields["issued_at"] + timedelta(days=8)})
    assert "première autorisation" in message


def test_an_expiry_more_than_thirty_days_after_reception_is_refused(db: PgTestDatabase, deployment: uuid.UUID) -> None:
    fields = authorization(deployment, 1, at=RECEIVED - timedelta(days=24))  # 7 jours, mais reçue 31 jours avant
    assert "30 jours" in refused(db.as_role(WRITER), fields)


def test_an_inscription_behind_the_last_one_is_refused(db: PgTestDatabase, deployment: uuid.UUID) -> None:
    writer = db.as_role(WRITER)
    call(writer, INSCRIBE, authorization(deployment, 1))
    assert "horloge" in refused(writer, authorization(deployment, 2, at=RECEIVED - timedelta(seconds=1)))


def test_an_authorization_for_another_installation_is_refused(db: PgTestDatabase, deployment: uuid.UUID) -> None:
    del deployment
    assert "autre installation" in refused(db.as_role(WRITER), authorization(uuid.uuid4()))


def test_an_authorization_without_any_identity_is_refused(db: PgTestDatabase) -> None:
    assert "autre installation" in refused(db.as_role(WRITER), authorization(uuid.uuid4()))


def test_a_revoked_key_never_signs_again(db: PgTestDatabase, deployment: uuid.UUID) -> None:
    writer = db.as_role(WRITER)
    call(writer, INSCRIBE, authorization(deployment, 1))
    call(writer, INSCRIBE, revoking(revoked_key_id=SIGNER.key_id))
    assert "révoqué" in refused(writer, authorization(deployment, 99))


def test_a_new_identity_keeps_the_history_and_its_revocations(db: PgTestDatabase, deployment: uuid.UUID) -> None:
    writer = db.as_role(WRITER)
    call(writer, INSCRIBE, authorization(deployment, 1))
    call(writer, INSCRIBE, revoking(revoked_key_id=SIGNER.key_id))
    renewed = uuid.uuid4()
    call(writer, CREATE_IDENTITY, {"deployment_id": renewed})
    assert "autre installation" in refused(writer, authorization(deployment, 2))
    assert "révoqué" in refused(writer, authorization(renewed, 1))
    with pytest.raises(DBAPIError):  # une identité ne sert qu'une fois
        call(writer, CREATE_IDENTITY, {"deployment_id": renewed})


@pytest.mark.parametrize(
    "over",
    [
        {"key_id": "owner-2026"},
        {"kind": "REVOCATION"},
        {"raw": b""},
        {"sequence": 0},
    ],
)
def test_the_table_refuses_a_malformed_entry(db: PgTestDatabase, deployment: uuid.UUID, over: dict[str, Any]) -> None:
    with pytest.raises(DBAPIError):
        call(db.as_role(WRITER), INSCRIBE, authorization(deployment) | over)


# --- ajout seul et concurrence ---------------------------------------------------------------------------------------


# Une colonne ordinaire : ``rank`` est une identité ``GENERATED ALWAYS``, refusée avant le déclencheur.
COLUMN = {"deployment_identity": "created_at", "ai_spend_register": "key_id"}


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE tia.{table} SET {column} = {column}",
        "DELETE FROM tia.{table}",
        "TRUNCATE tia.{table}",
    ],
)
@pytest.mark.parametrize("table", r.SPEND_TABLES)
def test_nothing_changes_once_written_even_for_the_owner(
    db: PgTestDatabase, deployment: uuid.UUID, statement: str, table: str
) -> None:
    call(db.as_role(WRITER), INSCRIBE, authorization(deployment))
    with pytest.raises(DBAPIError, match="ajout seul"), db.as_role(r.OWNER_ROLE).begin() as connection:
        connection.execute(text(statement.format(table=table, column=COLUMN[table])))


def test_concurrent_inscriptions_of_one_sequence_let_exactly_one_through(
    db: PgTestDatabase, deployment: uuid.UUID
) -> None:
    writer = db.as_role(WRITER)
    candidates = [authorization(deployment, 1) for _ in range(6)]
    start = threading.Barrier(len(candidates))
    outcomes: list[bool] = []
    lock = threading.Lock()

    def attempt(fields: dict[str, Any]) -> None:
        start.wait()
        try:
            call(writer, INSCRIBE, fields)
            ok = True
        except DBAPIError:
            ok = False
        with lock:
            outcomes.append(ok)

    threads = [threading.Thread(target=attempt, args=(fields,)) for fields in candidates]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert sorted(outcomes) == [False] * 5 + [True]


# --- garde de la migration ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("setup", "named"),
    [
        (
            f"{DEFAULTS} INSERT ON TABLES TO {r.MODEL_SERVICE_ROLE}",
            f"{r.MODEL_SERVICE_ROLE} INSERT tia.ai_spend_register",
        ),
        (
            f"{DEFAULTS} SELECT ON TABLES TO tia_ui",
            "tia_ui SELECT tia.deployment_identity",
        ),
        (
            f"{DEFAULTS} USAGE ON SEQUENCES TO tia_ui",
            "tia_ui USAGE tia.ai_spend_register_rank_seq",
        ),
    ],
)
def test_the_guard_cancels_the_migration_on_any_surviving_right(pg_db: PgTestDatabase, setup: str, named: str) -> None:
    """Droit hérité des privilèges par défaut : le ``REVOKE`` de ``PUBLIC`` ne le retire pas, la garde doit annuler."""
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, PREVIOUS, environment_kind=EnvironmentKind.SIMULATION)
        with engine.begin() as connection:
            connection.execute(text(setup))
        with pytest.raises(DBAPIError) as caught:
            migrate.upgrade(engine, REVISION)
        assert named in str(caught.value.orig)
        assert migrate.current_revision(engine) == PREVIOUS


def test_a_grant_to_public_is_removed_before_the_guard_and_never_survives(pg_db: PgTestDatabase) -> None:
    """``GRANT ... TO PUBLIC`` par défaut sur tables, séquences et fonctions : le ``REVOKE`` explicite le retire ; si
    l'un d'eux manquait, la garde annulerait (cas ``PUBLIC`` de la garde, vérifié par la matrice ci-dessus)."""
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, PREVIOUS, environment_kind=EnvironmentKind.SIMULATION)
        with engine.begin() as connection:
            for kind in ("TABLES", "SEQUENCES", "FUNCTIONS"):
                privilege = {"TABLES": "ALL", "SEQUENCES": "ALL", "FUNCTIONS": "EXECUTE"}[kind]
                connection.execute(text(f"{DEFAULTS} {privilege} ON {kind} TO PUBLIC"))
        migrate.upgrade(engine, REVISION)
        with engine.connect() as connection:
            for table in r.SPEND_TABLES:
                assert not connection.execute(
                    text("SELECT has_table_privilege('tia_ui', :rel, 'SELECT')"), {"rel": f"tia.{table}"}
                ).scalar_one()
            for signature in r.SPEND_FUNCTION_GRANTS:
                assert not connection.execute(
                    text("SELECT has_function_privilege('tia_ui', :fn, 'EXECUTE')"), {"fn": f"tia.{signature}"}
                ).scalar_one()


def test_a_membership_in_the_writer_role_cancels_the_migration(pg_db: PgTestDatabase) -> None:
    """Appartenance de grappe : nettoyée dans tous les cas, elle ne doit pas survivre à l'essai."""
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, PREVIOUS, environment_kind=EnvironmentKind.SIMULATION)
        with engine.begin() as connection:
            connection.execute(text(f"GRANT {WRITER} TO tia_ui"))
        try:
            with pytest.raises(DBAPIError) as caught:
                migrate.upgrade(engine, REVISION)
            assert "tia_ui EXECUTE tia.ai_spend_inscribe" in str(caught.value.orig)
        finally:
            with engine.begin() as connection:
                connection.execute(text(f"REVOKE {WRITER} FROM tia_ui"))


# --- montée, descente ------------------------------------------------------------------------------------------------


def test_the_migration_goes_up_down_and_up(pg_db: PgTestDatabase) -> None:
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, REVISION, environment_kind=EnvironmentKind.SIMULATION)
        migrate.downgrade(engine, PREVIOUS)
        with engine.connect() as connection:
            assert connection.execute(text("SELECT to_regclass('tia.ai_spend_register')")).scalar_one() is None
        migrate.upgrade(engine, REVISION)
        assert migrate.current_revision(engine) == REVISION


@pytest.mark.parametrize("table", r.SPEND_TABLES)
def test_the_downgrade_is_refused_over_any_row_without_quoting_it(pg_db: PgTestDatabase, table: str) -> None:
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, REVISION, environment_kind=EnvironmentKind.SIMULATION)
        deployment = uuid.uuid4()
        with engine.begin() as connection:
            connection.execute(text(f"SET ROLE {WRITER}"))
            connection.execute(CREATE_IDENTITY, {"deployment_id": deployment})
            if table == "ai_spend_register":
                connection.execute(INSCRIBE, authorization(deployment))
        with pytest.raises(DBAPIError) as caught:
            migrate.downgrade(engine, PREVIOUS)
        message = str(caught.value.orig)
        assert "contient des lignes" in message and str(deployment) not in message
        assert migrate.current_revision(engine) == REVISION
