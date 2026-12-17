"""Registre des autorisations de dépense et identité de l'installation (ADR 0041 révisée, N7-2 ; migration au numéro
provisoire, lu dans le module), sur des bases jetables seulement.

Cas : hypothèse H-SPEND-1 (identifiant système lisible sous les rôles réels, sans superutilisateur) ; ``tia_models`` et
``tia_ui`` ne peuvent ni écrire ni exécuter ; écriture par les fonctions seules ; règles d'inscription revérifiées par
la base, messages sans valeur ; ajout seul ; inscriptions concurrentes sérialisées ; matrice de droits ; garde qui
annule la migration sur un droit survivant ; montée, descente et remontée ; descente refusée sur un historique.

Décision V17-k : rôle d'écriture dédié (sans connexion, sans attribut dangereux, sans aucun droit sur les plafonds ni
sur les objets des modèles ; ``tia_ops`` n'a plus aucun droit sur le registre) ; réservation sous le montant signé,
quotidien et par enveloppe, quels que soient les plafonds en base, y compris sous concurrence.

Aucune exécution sur le poste (horloge de WSL2) : la preuve vient de la CI.
"""

from __future__ import annotations

import importlib.util
import threading
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from tests.integration.test_model_budgets import caps_with, ledger
from tests.integration.test_model_budgets import scope as budget_scope
from tests.pg_support import PgTestDatabase, service_roles
from tests.spend_authorization_support import EphemeralSigner, EphemeralVerifier, payload, revocation
from traderia.core.provenance import EnvironmentKind
from traderia.models_gateway.envelopes import BudgetEnvelopes, Envelope, signed_bound
from traderia.models_gateway.pg_ledger import record_caps
from traderia.storage.db import migrate
from traderia.storage.db import roles as r
from traderia.storage.db.settings import url_for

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
    roles = (*service_roles(), "tia_ui", WRITER)
    with db.engine.connect() as connection:
        for table in r.SPEND_TABLES:
            for role in roles:
                for privilege in TABLE_PRIVILEGES:
                    held = connection.execute(
                        text("SELECT has_table_privilege(:role, :rel, :priv)"),
                        {"role": role, "rel": f"tia.{table}", "priv": privilege},
                    ).scalar_one()
                    assert held is _expected(table, role, privilege), (role, privilege, table)
        for signature, allowed in {**r.SPEND_FUNCTION_GRANTS, **r.SPEND_BOUND_FUNCTION_GRANTS}.items():
            for role in roles:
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
    """Appartenance de grappe : nettoyée dans tous les cas, elle ne doit pas survivre à l'essai. Le rôle d'écriture est
    un rôle de grappe : il peut exister avant la migration (essai précédent) ; il est alors repris tel quel."""
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, PREVIOUS, environment_kind=EnvironmentKind.SIMULATION)
        with engine.begin() as connection:
            connection.execute(text(MIGRATION.writer_role_setup()))
            connection.execute(text(f"GRANT {WRITER} TO tia_ui"))
        try:
            with pytest.raises(DBAPIError) as caught:
                migrate.upgrade(engine, REVISION)
            assert "le rôle d'écriture a une appartenance" in str(caught.value.orig)
            assert migrate.current_revision(engine) == PREVIOUS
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
            connection.execute(text(f"SET LOCAL ROLE {WRITER}"))
            connection.execute(CREATE_IDENTITY, {"deployment_id": deployment})
            if table == "ai_spend_register":
                connection.execute(INSCRIBE, authorization(deployment))
        with pytest.raises(DBAPIError) as caught:
            migrate.downgrade(engine, PREVIOUS)
        message = str(caught.value.orig)
        assert "contient des lignes" in message and str(deployment) not in message
        assert migrate.current_revision(engine) == REVISION


# --- rôle d'écriture dédié (option B, décision V17-k) -----------------------------------------------------------------


def test_the_writer_role_cannot_log_in_and_has_no_dangerous_attribute(db: PgTestDatabase) -> None:
    with db.engine.connect() as connection:
        attributes = connection.execute(
            text(
                "SELECT rolcanlogin, rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls "
                "FROM pg_roles WHERE rolname = :name"
            ),
            {"name": WRITER},
        ).one()
        members = connection.execute(
            text(
                "SELECT count(*) FROM pg_auth_members AS m JOIN pg_roles AS o ON o.oid IN (m.roleid, m.member) "
                "WHERE o.rolname = :name"
            ),
            {"name": WRITER},
        ).scalar_one()
    assert not any(attributes) and members == 0


def test_the_writer_can_touch_neither_the_budget_caps_nor_any_model_object(db: PgTestDatabase) -> None:
    with pytest.raises(DBAPIError, match="permission denied"):
        record_caps(
            db.as_role(WRITER),
            {"global": Decimal(1), "shadow": Decimal(0)},
            policy_version=1,
            policy_sha256="0" * 64,
            authorization_sha256="0" * 64,
        )
    with db.engine.connect() as connection:
        for signature in (*r.MODEL_FUNCTION_GRANTS, *r.SPEND_BOUND_FUNCTION_GRANTS):
            held = connection.execute(
                text("SELECT has_function_privilege(:role, :fn, 'EXECUTE')"), {"role": WRITER, "fn": f"tia.{signature}"}
            ).scalar_one()
            assert held is False, signature
        for table in r.MODEL_TABLES:
            for privilege in TABLE_PRIVILEGES:
                held = connection.execute(
                    text("SELECT has_table_privilege(:role, :rel, :priv)"),
                    {"role": WRITER, "rel": f"tia.{table}", "priv": privilege},
                ).scalar_one()
                assert held is False, (table, privilege)


def test_the_administration_role_can_neither_inscribe_nor_read_the_register(
    db: PgTestDatabase, deployment: uuid.UUID
) -> None:
    ops = db.as_role("tia_ops")
    for statement, params in (
        (INSCRIBE, authorization(deployment)),
        (CREATE_IDENTITY, {"deployment_id": uuid.uuid4()}),
        (text("SELECT count(*) FROM tia.ai_spend_register"), {}),
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            call(ops, statement, params)


# --- réservation sous le montant signé (décision V17-k) ---------------------------------------------------------------


def _signed(daily: str, envelope: Envelope = "TRADERS", amount: str = "5") -> Any:
    envelopes = BudgetEnvelopes(
        traders_daily_usd=Decimal(amount), lab_daily_usd=Decimal(amount), common_daily_usd=Decimal(amount)
    )
    return signed_bound(envelopes, daily_usd=Decimal(daily), envelope=envelope)


def test_the_signed_daily_amount_bounds_a_reservation_whatever_the_caps(db: PgTestDatabase) -> None:
    caps_with(db, {})  # plafonds en base au maximum
    book = ledger(db)
    signed = _signed("0.30")
    for _ in range(3):
        assert book.reserve(uuid.uuid4(), budget_scope(), Decimal("0.10"), signed) is None
    refused = book.reserve(uuid.uuid4(), budget_scope(), Decimal("0.10"), signed)
    assert refused is not None and refused.key[:2] == ("signed", "global")
    assert refused.cap == Decimal("0.30") and refused.committed == Decimal("0.30")


def test_the_signed_envelope_amount_is_shared_by_its_roles(db: PgTestDatabase) -> None:
    caps_with(db, {})
    book = ledger(db)
    traders = _signed("5", amount="0.20")
    assert book.reserve(uuid.uuid4(), budget_scope(role="TRADE_DECISION"), Decimal("0.15"), traders) is None
    refused = book.reserve(uuid.uuid4(), budget_scope(role="MARKET_SCAN"), Decimal("0.10"), traders)
    assert refused is not None and refused.key[:2] == ("signed", "TRADERS")
    research = _signed("5", envelope="LAB", amount="0.20")
    assert book.reserve(uuid.uuid4(), budget_scope(role="RESEARCH"), Decimal("0.10"), research) is None


def test_a_role_outside_the_signed_envelope_reserves_nothing(db: PgTestDatabase) -> None:
    caps_with(db, {})
    book = ledger(db)
    refused = book.reserve(uuid.uuid4(), budget_scope(role="RESEARCH"), Decimal("0.10"), _signed("5"))
    assert refused is not None and refused.key[:2] == ("signed", "TRADERS")
    with db.engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM tia.model_budget_reservations")).scalar_one() == 0


def test_concurrent_signed_reservations_never_pass_the_signed_amount(db: PgTestDatabase) -> None:
    caps_with(db, {})
    book = ledger(db)
    signed = _signed("1.00")
    start = threading.Barrier(20)

    def one(_: int) -> bool:
        start.wait()
        return book.reserve(uuid.uuid4(), budget_scope(), Decimal("0.10"), signed) is None

    with ThreadPoolExecutor(max_workers=20) as pool:
        accepted = sum(pool.map(one, range(20)))
    assert accepted == 10


# --- ouverture temporaire du rôle d'écriture : échéance, arrêt brutal, sessions restées ouvertes (E5d) ----------------
# Le rôle d'écriture est un rôle de grappe : chaque essai le referme dans tous les cas. Les connexions sont de vraies
# connexions sous ``tia_spend_admin`` (``session_user``), comme celles du propriétaire, et non un ``SET ROLE``.


def _admin(db: PgTestDatabase, sql: str) -> None:
    with db.engine.begin() as connection:
        connection.execute(text(sql))


def _open_writer(db: PgTestDatabase, until: str | None) -> None:
    deadline = f" VALID UNTIL '{until}'" if until else ""
    _admin(db, f"ALTER ROLE {WRITER} LOGIN{deadline}")


def _writer_login(db: PgTestDatabase) -> Engine:
    """Connexion directe sous le rôle d'écriture, sans pool : une session réelle, fermée à la fin de l'essai."""
    return create_engine(url_for(db.settings, WRITER, None, database=db.name), poolclass=NullPool)


def _close_writer(db: PgTestDatabase) -> None:
    for statement in MIGRATION.writer_close_statements():
        _admin(db, statement)


@pytest.fixture
def writer_session(db: PgTestDatabase) -> Iterator[Any]:
    engine = _writer_login(db)
    try:
        yield engine
    finally:
        _close_writer(db)
        engine.dispose()


def test_a_session_still_connected_after_the_deadline_can_no_longer_inscribe(
    db: PgTestDatabase, writer_session: Engine
) -> None:
    """Arrêt brutal : personne n'a refermé le rôle. L'échéance passée, une session restée ouverte ne peut plus rien
    inscrire, même sans ``pg_terminate_backend`` : la base revérifie l'ouverture à chaque appel."""
    _open_writer(db, (datetime.now(UTC) + timedelta(hours=1)).isoformat())
    with writer_session.connect() as connection:
        assert connection.execute(text("SELECT session_user")).scalar_one() == WRITER
        connection.execute(CREATE_IDENTITY, {"deployment_id": uuid.uuid4()})
        connection.commit()
        _admin(db, f"ALTER ROLE {WRITER} VALID UNTIL '{(datetime.now(UTC) - timedelta(seconds=1)).isoformat()}'")
        with pytest.raises(DBAPIError) as caught:
            connection.execute(CREATE_IDENTITY, {"deployment_id": uuid.uuid4()})
        assert "ouverture du rôle d'écriture" in str(caught.value.orig)
        connection.rollback()
        deployment = connection.execute(
            text("SELECT deployment_id FROM tia.deployment_identity ORDER BY rank DESC LIMIT 1")
        ).scalar_one()
        with pytest.raises(DBAPIError) as caught:
            connection.execute(INSCRIBE, authorization(deployment))
        assert "ouverture du rôle d'écriture" in str(caught.value.orig)


@pytest.mark.parametrize("until", [None, "infinity"], ids=["no-deadline", "infinity"])
def test_an_opening_without_a_finite_deadline_writes_nothing(
    db: PgTestDatabase, writer_session: Engine, until: str | None
) -> None:
    _open_writer(db, until)
    with writer_session.connect() as connection, pytest.raises(DBAPIError) as caught:
        connection.execute(CREATE_IDENTITY, {"deployment_id": uuid.uuid4()})
    assert "ouverture du rôle d'écriture" in str(caught.value.orig)


def test_a_role_closed_while_a_session_is_open_writes_nothing(db: PgTestDatabase, writer_session: Engine) -> None:
    _open_writer(db, (datetime.now(UTC) + timedelta(hours=1)).isoformat())
    with writer_session.connect() as connection:
        connection.execute(text("SELECT 1"))
        _admin(db, f"ALTER ROLE {WRITER} NOLOGIN")
        with pytest.raises(DBAPIError) as caught:
            connection.execute(CREATE_IDENTITY, {"deployment_id": uuid.uuid4()})
        assert "ouverture du rôle d'écriture" in str(caught.value.orig)


def test_closing_ends_every_session_of_the_writer_and_its_login(db: PgTestDatabase, writer_session: Engine) -> None:
    _open_writer(db, (datetime.now(UTC) + timedelta(hours=1)).isoformat())
    with writer_session.connect() as connection:
        connection.execute(text("SELECT 1"))
        _close_writer(db)
        with pytest.raises(DBAPIError):
            connection.execute(text("SELECT 1"))  # session terminée par la fermeture
    with db.engine.connect() as admin:
        attributes = admin.execute(
            text(
                "SELECT rolcanlogin, rolpassword IS NULL, rolvaliduntil = '-infinity' FROM pg_authid WHERE rolname = :n"
            ),
            {"n": WRITER},
        ).one()
        sessions = admin.execute(
            text("SELECT count(*) FROM pg_stat_activity WHERE usename = :n"), {"n": WRITER}
        ).scalar_one()
    assert attributes[0] is False and attributes[1] is True and attributes[2] is True
    assert sessions == 0
    with pytest.raises(DBAPIError), _writer_login(db).connect():
        pass  # plus aucune connexion possible


def test_the_service_roles_through_set_role_are_unaffected_by_the_deadline(
    db: PgTestDatabase, deployment: uuid.UUID
) -> None:
    """Témoin : les essais et l'administration passent par ``SET ROLE`` depuis un superutilisateur ; la garde ne vise
    que les sessions ouvertes sous le rôle d'écriture lui-même. Une appartenance à ce rôle reste interdite (garde de
    la migration), donc aucun autre rôle ne peut l'endosser."""
    assert call(db.as_role(WRITER), INSCRIBE, authorization(deployment)) >= 1


# --- ouverture par writer_open_statements : transaction à la fermeture, ancienne session, séparation intacte (V25) ----


def _open_writer_properly(db: PgTestDatabase, until: datetime) -> None:
    """Ouverture telle que le runbook l'impose : la fermeture complète d'abord, puis la connexion jusqu'à l'échéance."""
    for statement in MIGRATION.writer_open_statements(until, now=datetime.now(UTC)):
        _admin(db, statement)


def _close_writer_within(db: PgTestDatabase, seconds: int) -> None:
    """Fermeture bornée dans le temps : elle ne doit attendre aucun verrou tenu par une session du rôle."""
    with db.engine.begin() as connection:
        connection.execute(text(f"SET LOCAL statement_timeout = '{seconds}s'"))
        for statement in MIGRATION.writer_close_statements():
            connection.execute(text(statement))


def _register_rows(db: PgTestDatabase) -> int:
    with db.engine.connect() as connection:
        return int(connection.execute(text("SELECT count(*) FROM tia.ai_spend_register")).scalar_one())


def test_a_transaction_open_at_closing_is_ended_and_inscribes_nothing(
    db: PgTestDatabase, writer_session: Engine
) -> None:
    """Une inscription non validée au moment de la fermeture est perdue, jamais écrite à moitié ; la fermeture n'attend
    pas le verrou ``SHARE ROW EXCLUSIVE`` que tient la transaction."""
    _open_writer_properly(db, datetime.now(UTC) + timedelta(hours=1))
    with writer_session.connect() as connection:
        connection.execute(CREATE_IDENTITY, {"deployment_id": uuid.uuid4()})
        connection.commit()
        deployment = connection.execute(
            text("SELECT deployment_id FROM tia.deployment_identity ORDER BY rank DESC LIMIT 1")
        ).scalar_one()
        assert connection.execute(INSCRIBE, authorization(deployment)).scalar_one() >= 1  # transaction encore ouverte
        _close_writer_within(db, 5)
        with pytest.raises(DBAPIError):
            connection.commit()  # session terminée par la fermeture : la validation n'a pas lieu
    assert _register_rows(db) == 0
    with db.engine.connect() as admin:
        sessions = admin.execute(
            text("SELECT count(*) FROM pg_stat_activity WHERE usename = :n"), {"n": WRITER}
        ).scalar_one()
    assert sessions == 0


def test_an_old_session_cannot_write_again_after_a_new_opening(db: PgTestDatabase, writer_session: Engine) -> None:
    """Arrêt brutal sans fermeture, échéance passée, puis nouvelle ouverture : la session de l'ouverture précédente,
    restée connectée, ne reprend pas ses écritures ; une session de la nouvelle ouverture écrit."""
    _open_writer_properly(db, datetime.now(UTC) + timedelta(hours=1))
    with writer_session.connect() as old:
        old.execute(CREATE_IDENTITY, {"deployment_id": uuid.uuid4()})
        old.commit()
        _admin(db, f"ALTER ROLE {WRITER} VALID UNTIL '{(datetime.now(UTC) - timedelta(seconds=1)).isoformat()}'")
        _open_writer_properly(db, datetime.now(UTC) + timedelta(hours=1))
        with pytest.raises(DBAPIError):
            old.execute(CREATE_IDENTITY, {"deployment_id": uuid.uuid4()})
    fresh = _writer_login(db)
    try:
        with fresh.connect() as connection:
            connection.execute(CREATE_IDENTITY, {"deployment_id": uuid.uuid4()})
            connection.commit()
    finally:
        fresh.dispose()
    with db.engine.connect() as admin:
        identities = admin.execute(text("SELECT count(*) FROM tia.deployment_identity")).scalar_one()
    assert identities == 2  # la première ouverture et la nouvelle ; rien de l'ancienne session après la réouverture


def _separation(db: PgTestDatabase) -> tuple[Any, ...]:
    """Droits sur le registre, les fonctions et les objets des modèles ; attributs et appartenances du rédacteur."""
    roles = (*service_roles(), "tia_ui", WRITER)
    signatures = (*r.SPEND_FUNCTION_GRANTS, *r.SPEND_BOUND_FUNCTION_GRANTS, *r.MODEL_FUNCTION_GRANTS)
    with db.engine.connect() as connection:
        tables = tuple(
            connection.execute(
                text("SELECT has_table_privilege(:role, :rel, :priv)"),
                {"role": role, "rel": f"tia.{table}", "priv": privilege},
            ).scalar_one()
            for table in (*r.SPEND_TABLES, *r.MODEL_TABLES)
            for role in roles
            for privilege in TABLE_PRIVILEGES
        )
        functions = tuple(
            connection.execute(
                text("SELECT has_function_privilege(:role, :fn, 'EXECUTE')"), {"role": role, "fn": f"tia.{signature}"}
            ).scalar_one()
            for signature in signatures
            for role in roles
        )
        attributes = connection.execute(
            text(
                "SELECT rolsuper, rolcreatedb, rolcreaterole, rolreplication, rolbypassrls FROM pg_roles "
                "WHERE rolname = :name"
            ),
            {"name": WRITER},
        ).one()
        members = connection.execute(
            text(
                "SELECT count(*) FROM pg_auth_members AS m JOIN pg_roles AS o ON o.oid IN (m.roleid, m.member) "
                "WHERE o.rolname = :name"
            ),
            {"name": WRITER},
        ).scalar_one()
    return tables, functions, tuple(attributes), members


def test_an_opening_cycle_leaves_role_separation_and_signed_bounds_intact(
    db: PgTestDatabase, writer_session: Engine
) -> None:
    before = _separation(db)
    _open_writer_properly(db, datetime.now(UTC) + timedelta(hours=1))
    with writer_session.connect() as connection:
        connection.execute(CREATE_IDENTITY, {"deployment_id": uuid.uuid4()})
        connection.commit()
        deployment = connection.execute(
            text("SELECT deployment_id FROM tia.deployment_identity ORDER BY rank DESC LIMIT 1")
        ).scalar_one()
        connection.execute(INSCRIBE, authorization(deployment))
        connection.commit()
    _close_writer(db)
    assert _separation(db) == before
    assert not any(before[2]) and before[3] == 0
    with db.engine.connect() as admin:
        assert (
            admin.execute(text("SELECT rolcanlogin FROM pg_roles WHERE rolname = :n"), {"n": WRITER}).scalar_one()
            is False
        )
    for statement, params in (
        (INSCRIBE, authorization(deployment, sequence=2)),
        (text("SELECT count(*) FROM tia.ai_spend_register"), {}),
    ):
        with pytest.raises(DBAPIError, match="permission denied"):
            call(db.as_role("tia_ops"), statement, params)
    caps_with(db, {})
    book = ledger(db)
    signed = _signed("0.20")
    for _ in range(2):
        assert book.reserve(uuid.uuid4(), budget_scope(), Decimal("0.10"), signed) is None
    refused = book.reserve(uuid.uuid4(), budget_scope(), Decimal("0.10"), signed)
    assert refused is not None and refused.key[:2] == ("signed", "global")
