"""Journal durable des lectures (blocage durable v2.1, D6) : migration à numéro provisoire, rang 3.

Ce que la base doit prouver, et que le port en mémoire ne prouvait pas :

- **numéros sans trou** : le connecteur (``tia_exec``) publie par une seule fonction, qui donne le numéro sous le verrou
  du compte ; des publications concurrentes donnent 1..N sans trou ni doublon ;
- **le connecteur ne peut rien effacer** : aucun droit direct sur les tables, ni ``INSERT``, ni ``UPDATE``, ni
  ``DELETE`` ; il ne peut ni marquer une lecture traitée, ni faire le ménage ;
- **tout ou rien** : le contrôle (``tia_control``) écrit en une fonction le numéro traité, l'état, les blocages et les
  lectures à garder ; une erreur n'écrit rien. Une lecture déjà traitée ou inexistante est refusée « hors d'ordre » ;
- **un seul contrôle par compte** ; un autre identifiant ne peut ni réclamer le compte ni écrire ;
- **blocages en ajout seul pour tous**, propriétaire des objets compris : aucune fonction ne lève un
  ``EVIDENCE_MISSING`` (D6 : levée non accordée) ;
- **ménage** par ``tia_ops`` seulement : lectures traitées et non gardées ; les lectures non traitées, gardées, la
  dernière traitée (lecture précédente au redémarrage) et tous les blocages restent ;
- **journal plein** : 24 h de lectures non traitées, la publication est refusée et rien n'est effacé ;
- **provenance** : une base SIMULATION n'accepte que SIMULATED, une base OPERATIONAL que XM.

Données synthétiques seulement. Un résultat prouve le SQL contre PostgreSQL 16 ; il ne qualifie ni l'horloge ni le
poste.
"""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from tests.pg_support import PgTestDatabase
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db import roles as r

pytestmark = pytest.mark.integration

ACCOUNT = "xm-demo-a"
T0 = datetime(2027, 3, 10, 9, 0, tzinfo=UTC)
CONTROLLER = uuid.UUID("0190a000-0000-7000-8000-000000000001")
OTHER_CONTROLLER = uuid.UUID("0190a000-0000-7000-8000-000000000002")
BODY: dict[str, object] = {"account": "synthetic", "positions": [], "orders": []}
IDENTITY_SHA = "a" * 64  # empreinte de l'identité de session lue (machine, compte, serveur) : jamais l'identité


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


def publish(
    db: PgTestDatabase,
    *,
    at: datetime = T0,
    origin: str = "SIMULATED",
    positions: int = 0,
    account: str = ACCOUNT,
    engine: Engine | None = None,
    body: dict[str, object] | None = None,
    identity_sha256: str = IDENTITY_SHA,
) -> int:
    with (engine or db.as_role("tia_exec")).begin() as connection:
        return int(
            connection.execute(
                text(
                    "SELECT tia.publish_durable_reading(:account, :identity, :origin, :started, :ended, :positions, "
                    "0, 0, CAST(:body AS jsonb))"
                ),
                {
                    "account": account,
                    "identity": identity_sha256,
                    "origin": origin,
                    "started": at,
                    "ended": at + timedelta(seconds=1),
                    "positions": positions,
                    "body": json.dumps(BODY if body is None else body),
                },
            ).scalar_one()
        )


def claim(db: PgTestDatabase, controller: uuid.UUID = CONTROLLER) -> bool:
    with db.as_role("tia_control").begin() as connection:
        return bool(
            connection.execute(
                text("SELECT tia.claim_durable_controller(:account, :controller)"),
                {"account": ACCOUNT, "controller": controller},
            ).scalar_one()
        )


def commit(
    db: PgTestDatabase,
    seq: int,
    *,
    blocks: list[dict[str, object]] | None = None,
    keep: list[int] | None = None,
    controller: uuid.UUID = CONTROLLER,
    state: dict[str, object] | None = None,
) -> None:
    with db.as_role("tia_control").begin() as connection:
        connection.execute(
            text(
                "SELECT tia.commit_durable_reading(:account, :controller, :seq, CAST(:state AS jsonb), "
                "CAST(:blocks AS jsonb), CAST(:keep AS bigint[]))"
            ),
            {
                "account": ACCOUNT,
                "controller": controller,
                "seq": seq,
                "state": json.dumps(state or {"seq": seq}),
                "blocks": json.dumps(blocks or []),
                "keep": keep or [],
            },
        )


def purge(db: PgTestDatabase, role: str = "tia_ops") -> int:
    with db.as_role(role).begin() as connection:
        return int(
            connection.execute(text("SELECT tia.purge_durable_readings(:account)"), {"account": ACCOUNT}).scalar_one()
        )


def scalar(db: PgTestDatabase, sql: str) -> object:
    with db.engine.connect() as connection:
        return connection.execute(text(sql), {"account": ACCOUNT}).scalar_one()


def seqs(db: PgTestDatabase) -> list[int]:
    with db.engine.connect() as connection:
        rows = connection.execute(
            text("SELECT reading_seq FROM tia.durable_readings WHERE account_ref = :account ORDER BY reading_seq"),
            {"account": ACCOUNT},
        )
        return [int(row[0]) for row in rows]


def evidence_block(first: int, last: int) -> dict[str, object]:
    return {
        "kind": "EVIDENCE_MISSING",
        "first_seq": first,
        "last_seq": last,
        "posed_at": (T0 + timedelta(minutes=5)).isoformat(),
        "reason": "silence de plus de 60 s avec une perte possible",
    }


def refused(engine: Engine, sql: str, params: dict[str, object] | None = None) -> None:
    with pytest.raises(DBAPIError), engine.begin() as connection:
        connection.execute(text(sql), params or {})


# --- Numéros sans trou ------------------------------------------------------------------------------------------------


def test_the_connector_publishes_numbers_without_gap(db: PgTestDatabase) -> None:
    assert [publish(db, at=T0 + timedelta(seconds=5 * i)) for i in range(3)] == [1, 2, 3]
    assert seqs(db) == [1, 2, 3]


def test_concurrent_publications_give_one_to_n_without_gap_or_duplicate(db: PgTestDatabase) -> None:
    results: list[int] = []
    errors: list[BaseException] = []
    lock = threading.Lock()
    engine = db.as_role("tia_exec")

    def worker(index: int) -> None:
        try:
            seq = publish(db, at=T0 + timedelta(seconds=index), engine=engine)
        except BaseException as error:
            errors.append(error)
            return
        with lock:
            results.append(seq)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == []
    assert sorted(results) == list(range(1, 13))
    assert seqs(db) == list(range(1, 13))


def test_accounts_are_numbered_apart(db: PgTestDatabase) -> None:
    publish(db)
    assert publish(db, account="xm-demo-b") == 1
    assert publish(db) == 2


# --- Droits ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("table", r.READINGS_TABLES)
def test_no_service_role_writes_a_journal_table_directly(db: PgTestDatabase, table: str) -> None:
    publish(db)
    for role in r.ALL_SERVICE_ROLES:
        engine = db.as_role(role)
        refused(engine, f"DELETE FROM tia.{table}")  # noqa: S608 - nom de table de la liste fermée
        refused(engine, f"UPDATE tia.{table} SET account_ref = account_ref")  # noqa: S608
        refused(engine, f"TRUNCATE tia.{table}")


def test_table_privileges_match_the_roles_module(db: PgTestDatabase) -> None:
    with db.engine.connect() as connection:
        for table in r.READINGS_TABLES:
            for role in r.ALL_SERVICE_ROLES:
                for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                    granted = connection.execute(
                        text("SELECT has_table_privilege(:role, :table, :privilege)"),
                        {"role": role, "table": f"tia.{table}", "privilege": privilege},
                    ).scalar_one()
                    expected = role in r.READINGS_TABLE_GRANTS[table].get(privilege, ())
                    assert granted is expected, (table, role, privilege)


def test_function_execution_matches_the_roles_module(db: PgTestDatabase) -> None:
    with db.engine.connect() as connection:
        for signature, allowed in r.READINGS_FUNCTION_GRANTS.items():
            for role in r.ALL_SERVICE_ROLES:
                granted = connection.execute(
                    text("SELECT has_function_privilege(:role, :function, 'EXECUTE')"),
                    {"role": role, "function": f"tia.{signature}"},
                ).scalar_one()
                assert granted is (role in allowed), (signature, role)


def test_the_connector_can_neither_mark_processed_nor_purge(db: PgTestDatabase) -> None:
    publish(db)
    claim(db)
    exec_engine = db.as_role("tia_exec")
    refused(exec_engine, "SELECT tia.claim_durable_controller(:a, :c)", {"a": ACCOUNT, "c": CONTROLLER})
    refused(
        exec_engine,
        "SELECT tia.commit_durable_reading(:a, :c, 1, '{}'::jsonb, '[]'::jsonb, '{}'::bigint[])",
        {"a": ACCOUNT, "c": CONTROLLER},
    )
    refused(exec_engine, "SELECT tia.purge_durable_readings(:a)", {"a": ACCOUNT})
    assert scalar(db, "SELECT processed_seq FROM tia.durable_reading_accounts WHERE account_ref = :account") == 0


def test_the_control_cannot_publish(db: PgTestDatabase) -> None:
    refused(
        db.as_role("tia_control"),
        "SELECT tia.publish_durable_reading(:a, repeat('a', 64), 'SIMULATED', now(), now(), 0, 0, 0, '{}'::jsonb)",
        {"a": ACCOUNT},
    )


def test_no_function_can_lift_or_change_a_block(db: PgTestDatabase) -> None:
    with db.engine.connect() as connection:
        names = {
            row[0]
            for row in connection.execute(
                text(
                    "SELECT p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                    "WHERE n.nspname = 'tia' AND p.proname LIKE '%durable%'"
                )
            )
        }
    assert names == set(r.READINGS_FUNCTIONS)
    assert not any(word in name for name in names for word in ("lift", "clear", "release", "unlock", "delete"))


# --- Tout ou rien, ordre, contrôle unique ----------------------------------------------------------------------------


def test_a_commit_writes_processed_number_state_blocks_and_kept_readings_together(db: PgTestDatabase) -> None:
    for i in range(3):
        publish(db, at=T0 + timedelta(minutes=i * 2), positions=1)
    assert claim(db)
    commit(db, 1)
    commit(db, 2, blocks=[evidence_block(1, 2)], keep=[1, 2], state={"seq": 2, "lock": False})
    assert scalar(db, "SELECT processed_seq FROM tia.durable_reading_accounts WHERE account_ref = :account") == 2
    assert scalar(db, "SELECT count(*) FROM tia.durable_blocks WHERE account_ref = :account") == 1
    assert scalar(db, "SELECT count(*) FROM tia.durable_reading_keep WHERE account_ref = :account") == 2
    state = scalar(db, "SELECT state FROM tia.durable_reading_accounts WHERE account_ref = :account")
    assert state == {"seq": 2, "lock": False}


def test_a_failing_commit_writes_nothing(db: PgTestDatabase) -> None:
    publish(db)
    publish(db, at=T0 + timedelta(minutes=2))
    claim(db)
    commit(db, 1)
    bad = {**evidence_block(1, 2), "kind": "SOMETHING_ELSE"}
    with pytest.raises(DBAPIError):
        commit(db, 2, blocks=[evidence_block(1, 2), bad], keep=[1, 2])
    assert scalar(db, "SELECT processed_seq FROM tia.durable_reading_accounts WHERE account_ref = :account") == 1
    assert scalar(db, "SELECT count(*) FROM tia.durable_blocks WHERE account_ref = :account") == 0
    assert scalar(db, "SELECT count(*) FROM tia.durable_reading_keep WHERE account_ref = :account") == 0


@pytest.mark.parametrize("seq", [1, 0, 3])
def test_a_reading_already_processed_or_absent_is_refused_out_of_order(db: PgTestDatabase, seq: int) -> None:
    publish(db)
    publish(db, at=T0 + timedelta(seconds=5))
    claim(db)
    commit(db, 1)
    with pytest.raises(DBAPIError, match="hors d'ordre"):
        commit(db, seq)
    assert scalar(db, "SELECT processed_seq FROM tia.durable_reading_accounts WHERE account_ref = :account") == 1


def test_one_controller_per_account(db: PgTestDatabase) -> None:
    publish(db)
    assert claim(db)
    assert claim(db)  # le même identifiant reprend son compte
    assert not claim(db, OTHER_CONTROLLER)
    with pytest.raises(DBAPIError):
        commit(db, 1, controller=OTHER_CONTROLLER)
    assert scalar(db, "SELECT processed_seq FROM tia.durable_reading_accounts WHERE account_ref = :account") == 0


def test_a_commit_without_a_claimed_controller_is_refused(db: PgTestDatabase) -> None:
    publish(db)
    with pytest.raises(DBAPIError):
        commit(db, 1)


# --- Ajout seul, ménage, journal plein -----------------------------------------------------------------------------


def test_blocks_and_kept_readings_are_append_only_even_for_the_owner(db: PgTestDatabase) -> None:
    publish(db)
    publish(db, at=T0 + timedelta(minutes=2), positions=1)
    claim(db)
    commit(db, 1)
    commit(db, 2, blocks=[evidence_block(1, 2)], keep=[1, 2])
    owner = db.as_role(r.OWNER_ROLE)
    for table in ("durable_blocks", "durable_reading_keep"):
        refused(owner, f"DELETE FROM tia.{table}")  # noqa: S608 - liste fermée
        refused(owner, f"UPDATE tia.{table} SET account_ref = account_ref")  # noqa: S608
        refused(owner, f"TRUNCATE tia.{table}")
    refused(owner, "DELETE FROM tia.durable_readings")
    refused(owner, "UPDATE tia.durable_readings SET body = '{}'::jsonb")
    assert scalar(db, "SELECT count(*) FROM tia.durable_blocks WHERE account_ref = :account") == 1


def test_purge_removes_only_processed_readings_that_are_not_kept(db: PgTestDatabase) -> None:
    for i in range(5):
        publish(db, at=T0 + timedelta(seconds=5 * i))
    claim(db)
    commit(db, 1)
    commit(db, 2, keep=[2])
    commit(db, 3)
    # 1 seulement : 2 est gardée, 3 est la dernière traitée (lecture précédente au redémarrage), 4 et 5 ne sont pas
    # traitées
    assert purge(db) == 1
    assert seqs(db) == [2, 3, 4, 5]
    assert purge(db) == 0


@pytest.mark.parametrize("role", ["tia_exec", "tia_control", "tia_ui", "tia_lab"])
def test_only_operations_can_purge(db: PgTestDatabase, role: str) -> None:
    publish(db)
    claim(db)
    commit(db, 1)
    with pytest.raises(DBAPIError):
        purge(db, role)
    assert seqs(db) == [1]


def test_the_next_number_never_reuses_a_purged_one(db: PgTestDatabase) -> None:
    publish(db)
    publish(db, at=T0 + timedelta(seconds=5))
    claim(db)
    commit(db, 1)
    commit(db, 2)
    assert purge(db) == 1
    assert seqs(db) == [2]
    assert publish(db, at=T0 + timedelta(seconds=10)) == 3


def test_a_full_journal_refuses_to_publish_and_erases_nothing(db: PgTestDatabase) -> None:
    publish(db, at=T0)
    publish(db, at=T0 + timedelta(hours=23))
    with pytest.raises(DBAPIError, match="24 h"):
        publish(db, at=T0 + timedelta(hours=24, seconds=2))
    assert seqs(db) == [1, 2]


# --- Provenance ------------------------------------------------------------------------------------------------------


def test_a_simulation_base_refuses_an_xm_reading(db: PgTestDatabase) -> None:
    with pytest.raises(DBAPIError):
        publish(db, origin="XM_DEMO")
    assert seqs(db) == []


def test_an_operational_base_refuses_a_simulated_reading(pg_db: PgTestDatabase) -> None:
    with pg_db.child(kind=EnvironmentKind.OPERATIONAL) as operational:
        with pytest.raises(DBAPIError):
            publish(operational, origin="SIMULATED")
        assert publish(operational, origin="XM_DEMO") == 1


@pytest.mark.parametrize("origin", ["EXTERNAL_HISTORICAL", "XM_REAL", ""])
def test_any_other_origin_is_refused(db: PgTestDatabase, origin: str) -> None:
    with pytest.raises(DBAPIError):
        publish(db, origin=origin)
    assert seqs(db) == []


# --- Identité du compte : jamais en clair -----------------------------------------------------------------------------


@pytest.mark.parametrize("key", ["login", "server", "expected_login", "expected_server"])
def test_a_body_carrying_the_account_identity_is_refused_at_any_depth(db: PgTestDatabase, key: str) -> None:
    with pytest.raises(DBAPIError):
        publish(db, body={key: "synthetic"})
    with pytest.raises(DBAPIError):
        publish(db, body={"account": {"nested": [{key: "synthetic"}]}})
    assert seqs(db) == []


@pytest.mark.parametrize("identity", ["", "A" * 64, "a" * 63, "g" * 64])
def test_the_identity_is_a_lowercase_sha256(db: PgTestDatabase, identity: str) -> None:
    with pytest.raises(DBAPIError):
        publish(db, identity_sha256=identity)
    assert seqs(db) == []
