"""Droits de ``tia_ui`` à la tête : exactement les dix objets lus par l'API (migration 0012).

Le premier test compare **tous** les droits effectifs du catalogue à ``roles.UI_COLUMN_GRANTS`` et
``roles.UI_VIEW_COLUMNS``, sans reprendre la requête de la migration. Il remplace, pour ``tia_ui`` seulement, les
matrices de ``test_pg_schema``, ``test_lab_registry_schema`` et ``test_model_budgets``. S'il échoue, une migration a
accordé ou retiré un droit à ``tia_ui`` : c'est la migration qu'il faut corriger, ou faire accepter.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import DBAPIError
from structlog.testing import capture_logs

from tests.factories import NOW as FACTORY_NOW
from tests.factories import account, command, management, mandate, symbol_spec
from tests.pg_support import PgTestDatabase
from traderia.api import read as api_read
from traderia.api.accounts import DeclaredAccounts
from traderia.api.schemas import Availability, ChainState
from traderia.api.views import Assembler
from traderia.control.registry import mandate_registry
from traderia.core.contracts.base import ContractModel
from traderia.core.contracts.enums import (
    XM_ORIGINS,
    DataOrigin,
    DealEntry,
    DealKind,
    DealReason,
    ExecutionOrigin,
    TradingMode,
)
from traderia.core.contracts.guardian import GuardianRules
from traderia.core.contracts.journal import DealRecord
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.core.signing import seal
from traderia.storage.chained_log import GENESIS, record_hash
from traderia.storage.db import migrate
from traderia.storage.db import roles as r
from traderia.storage.db.environment import EnvironmentStartupRefusedError, check_startup
from traderia.storage.db.records import ContractStore
from traderia.storage.db.streams import PgChainedStream

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 13, 9, 0, tzinfo=UTC)
REVISION, PREVIOUS = "0012", "0011"
MANDATES = "control.mandates"
TABLES = (
    *(f"tia.{t}" for t in (*r.ALL_TABLES, "environment", *r.MODEL_TABLES, *r.BUDGET_TABLES)),
    *(f"lab.{t}" for t in (*r.LAB_REGISTRY_TABLES, *r.LAB_VISIBILITY_TABLES)),
)
RESTRICTED = {f"tia.{t}" for t in r.UI_COLUMN_GRANTS}
NULLABLE = r.UI_SNAPSHOT_COLUMNS[3:]  # champs tirés de la charge ; les trois premiers viennent des colonnes
# Identité témoin, fictive : elle ne doit traverser ni une vue, ni une réponse, ni un message, ni un journal.
WITNESS_LOGIN, WITNESS_SERVER = 87654321, "Fictif-Serveur 7"
WITNESSES = (str(WITNESS_LOGIN), "Fictif-Serveur")


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


def refusal(engine: Engine, sql: str) -> str | None:
    with pytest.raises(DBAPIError) as caught, engine.begin() as connection:
        connection.execute(text(sql))
    return getattr(caught.value.orig, "sqlstate", None)


# Schémas hors système : ``tia``, ``lab``, ``public`` et tout schéma ajouté plus tard.
_USER = "left(n.nspname, 3) <> 'pg_' AND n.nspname <> 'information_schema'"
_RELATIONS = "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace"
_READABLE = f"{_USER} AND c.relkind IN ('r', 'p', 'v', 'm', 'f')"
RIGHTS_QUERIES = {
    "columns": (
        f"SELECT n.nspname || '.' || c.relname || '.' || a.attname || ':' || p.priv {_RELATIONS} "
        "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
        "CROSS JOIN unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'REFERENCES']) AS p(priv) "
        f"WHERE {_READABLE} AND has_column_privilege(:role, c.oid, a.attnum, p.priv)"
    ),
    "tables": (
        f"SELECT n.nspname || '.' || c.relname || ':' || p.priv {_RELATIONS} CROSS JOIN "
        "unnest(ARRAY['SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER']) AS p(priv) "
        f"WHERE {_READABLE} AND has_table_privilege(:role, c.oid, p.priv)"
    ),
    "sequences": (
        f"SELECT s.oid::regclass::text FROM (SELECT c.oid {_RELATIONS} WHERE {_USER} AND c.relkind = 'S' OFFSET 0) s "  # noqa: S608
        "WHERE has_sequence_privilege(:role, s.oid, 'USAGE, SELECT, UPDATE')"
    ),
    "functions": (
        "SELECT p.oid::regprocedure::text FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "  # noqa: S608
        f"WHERE {_USER} AND p.prorettype <> 'trigger'::regtype "
        "AND has_schema_privilege(:role, n.oid, 'USAGE') AND has_function_privilege(:role, p.oid, 'EXECUTE')"
    ),
    "named_function_grants": (
        "SELECT p.oid::regprocedure::text FROM pg_proc p CROSS JOIN LATERAL aclexplode(p.proacl) a "
        "JOIN pg_roles o ON o.oid = a.grantee WHERE o.rolname = :role"
    ),
    "schemas": (
        "SELECT n.nspname || ':' || p.priv FROM pg_namespace n CROSS JOIN unnest(ARRAY['USAGE', 'CREATE']) AS p(priv) "  # noqa: S608
        f"WHERE {_USER} AND n.nspname <> 'public' AND has_schema_privilege(:role, n.oid, p.priv)"
    ),
    "member_of": (
        "SELECT g.rolname FROM pg_auth_members m JOIN pg_roles g ON g.oid = m.roleid "
        "JOIN pg_roles o ON o.oid = m.member WHERE o.rolname = :role"
    ),
    "attributes": (
        "SELECT a.name FROM pg_roles o CROSS JOIN LATERAL (VALUES ('super', o.rolsuper), ('createdb', o.rolcreatedb), "
        "('createrole', o.rolcreaterole), ('bypassrls', o.rolbypassrls), ('replication', o.rolreplication)) "
        "AS a(name, held) WHERE o.rolname = :role AND a.held"
    ),
}


def effective_rights(engine: Engine) -> dict[str, set[str]]:
    """Tous les droits effectifs de ``tia_ui``, hérités de ``PUBLIC`` ou d'un autre rôle compris."""
    with engine.connect() as connection:
        return {
            kind: {str(value) for value in connection.execute(text(sql), {"role": r.UI_ROLE}).scalars()}
            for kind, sql in RIGHTS_QUERIES.items()
        }


def role_settings(engine: Engine) -> set[str]:
    with engine.connect() as connection:
        return set(
            connection.execute(
                text(
                    "SELECT unnest(s.setconfig) FROM pg_db_role_setting s JOIN pg_roles o ON o.oid = s.setrole "
                    "JOIN pg_database d ON d.oid = s.setdatabase "
                    "WHERE o.rolname = :role AND d.datname = current_database()"
                ),
                {"role": r.UI_ROLE},
            ).scalars()
        )


# --- 1. égalité avec le catalogue, à la tête ------------------------------------------------------------------------


def test_effective_rights_are_exactly_the_ten_objects(db: PgTestDatabase) -> None:
    """Base de simulation : les dix objets, plus les sept vues de la simulation (0019), absentes ailleurs."""
    assert len(r.UI_SIMULATION_VIEW_COLUMNS) == 7
    views = {**r.UI_VIEW_COLUMNS, **r.UI_SIMULATION_VIEW_COLUMNS}
    assert effective_rights(db.engine) == {
        "columns": {
            f"tia.{relation}.{column}:SELECT"
            for grants in (r.UI_COLUMN_GRANTS, views)
            for relation, columns in grants.items()
            for column in columns
        },
        "tables": {f"tia.{view}:SELECT" for view in views},
        "sequences": set(),
        "functions": set(),
        "named_function_grants": set(),
        "schemas": {"tia:USAGE"},
        "member_of": set(),
        "attributes": set(),
    }


def test_role_settings_are_local_to_the_database(db: PgTestDatabase) -> None:
    assert role_settings(db.engine) == {f"{name}={value}" for name, value in r.UI_ROLE_SETTINGS.items()}


# --- 2. refus réels -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("table", [t for t in TABLES if t not in RESTRICTED])
def test_every_other_table_is_denied_even_for_a_count(db: PgTestDatabase, table: str) -> None:
    assert refusal(db.as_role(r.UI_ROLE), f"SELECT count(*) FROM {table}") == "42501"  # noqa: S608


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT detail FROM tia.service_states",
        "SELECT payload FROM tia.kill_switch_states",
        "SELECT body FROM tia.document_registry",
        "SELECT * FROM tia.audit_events",
        "SELECT * FROM tia.server_clock",
        "SELECT payload FROM tia.account_snapshots",
        "SELECT login, server FROM tia.deals",
        "SELECT tia.environment_kind()",
        "SELECT tia.model_budget_committed('global')",
        "INSERT INTO tia.service_states (service, status, heartbeat_at) VALUES ('tia_ui', 'ok', now())",
        "UPDATE tia.service_states SET status = 'ok'",
        "DELETE FROM tia.kill_switch_states",
        "TRUNCATE tia.server_clock",
    ],
)
def test_hidden_columns_functions_and_writes_are_denied(db: PgTestDatabase, sql: str) -> None:
    assert refusal(db.as_role(r.UI_ROLE), sql) == "42501"


# --- 3. vue des photographies ---------------------------------------------------------------------------------------


def insert_raw(db: PgTestDatabase, ref: str, payload: str) -> None:
    """Charge quelconque, posée par l'administrateur : un cas que le contrat n'écrirait jamais."""
    with db.engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO tia.account_snapshots (snapshot_id, account_ref, mode, captured_at, data_origin, payload, "
                "payload_sha256) VALUES (:id, :ref, 'DEMO', :at, 'SIMULATED', :payload, :sha)"
            ),
            {
                "id": uuid4(),
                "ref": ref,
                "at": NOW,
                "payload": payload,
                "sha": hashlib.sha256(payload.encode()).hexdigest(),
            },
        )


def view_row(db: PgTestDatabase, ref: str) -> dict[str, Any]:
    sql = f"SELECT * FROM tia.{r.UI_SNAPSHOT_VIEW} WHERE account_ref = :ref"  # noqa: S608 - constante
    with db.as_role(r.UI_ROLE).connect() as connection:
        return dict(connection.execute(text(sql), {"ref": ref}).mappings().one())


def test_a_contract_snapshot_is_read_exactly_and_redacted(db: PgTestDatabase) -> None:
    store = ContractStore(db.as_role("tia_exec"))
    ref = "xm-demo-exact"
    common: dict[str, Any] = {"account_ref": ref, "login": 87654321, "server": "Fictif-Serveur 7", "leverage": 777}
    store.put(account(**common, captured_at=NOW - timedelta(minutes=5), balance=Decimal(1)))
    store.put(
        account(
            **common,
            captured_at=NOW,
            server_time=NOW,
            balance=Decimal("100.25"),
            equity=Decimal("-0.00000001"),
            margin=Decimal(0).quantize(Decimal("1e-8")),
            free_margin=Decimal("1E+5"),
        )
    )
    row = view_row(db, ref)
    assert tuple(row) == r.UI_SNAPSHOT_COLUMNS
    assert row == {
        "account_ref": ref,
        "captured_at": NOW,  # la plus récente seulement
        "data_origin": "SIMULATED",
        "balance": Decimal("100.25"),
        "equity": Decimal("-0.00000001"),
        "margin": Decimal(0),  # marge nulle : une valeur, pas une absence
        "free_margin": Decimal(100000),
        "currency": "USD",
        "margin_mode": "RETAIL_HEDGING",
        "terminal_connected": True,
        "trade_allowed": True,
        "open_positions": 0,
        "server_time": NOW,
    }
    for hidden in ("87654321", "Fictif-Serveur", "777"):
        assert hidden not in repr(row)


def test_a_value_hidden_in_an_exposed_field_does_not_cross_the_view(db: PgTestDatabase) -> None:
    leak = "login 87654321"
    insert_raw(db, "xm-demo-leak", json.dumps(dict.fromkeys((*NULLABLE, "positions"), leak)))
    row = view_row(db, "xm-demo-leak")
    assert {row[name] for name in NULLABLE} == {None}


@pytest.mark.parametrize(
    "payload",
    [
        "{pas du json",
        "[]",
        '"texte"',
        "null",
        "{}",
        '{"balance": "\\u0000"}',
        '{"balance": "' + "9" * 400 + '"}',
        '{"balance": 100.5, "equity": "1e5", "margin": "NaN", "free_margin": "Infinity"}',
        '{"currency": "USDX", "margin_mode": "AUTRE", "trade_allowed": "true", "terminal_connected": 1}',
        '{"server_time": "now"}',
        '{"server_time": "infinity"}',
        '{"server_time": "2026-13-45T10:00:00Z"}',
        '{"server_time": "0001-01-01T00:00:00+14:00"}',
    ],
)
def test_a_degraded_payload_is_unknown_and_never_breaks_the_other_accounts(db: PgTestDatabase, payload: str) -> None:
    tag = uuid4().hex[:8]
    bad, good = f"xm-demo-bad-{tag}", f"xm-demo-good-{tag}"
    insert_raw(db, bad, payload)
    insert_raw(db, good, '{"balance": "5"}')
    row = view_row(db, bad)
    assert {row[name] for name in NULLABLE} == {None}
    rows = {s.account_ref: s for s in api_read.PgReadRepository(db.as_role(r.UI_ROLE)).latest_snapshots()}
    assert rows[bad].balance is None
    assert rows[good].balance == Decimal(5)


def test_the_view_is_owned_protected_and_closed_to_the_others(db: PgTestDatabase) -> None:
    view = f"tia.{r.UI_SNAPSHOT_VIEW}"
    with db.engine.connect() as connection:
        owner, options, row_security = connection.execute(
            text(
                "SELECT pg_get_userbyid(v.relowner), v.reloptions, t.relrowsecurity FROM pg_class v, pg_class t "
                "WHERE v.oid = to_regclass(:v) AND t.oid = 'tia.account_snapshots'::regclass"
            ),
            {"v": view},
        ).one()
    assert owner == r.OWNER_ROLE
    assert options == ["security_barrier=true"]
    assert row_security is False
    for role in r.ALL_SERVICE_ROLES:
        if role != r.UI_ROLE:
            assert refusal(db.as_role(role), f"SELECT count(*) FROM {view}") == "42501"  # noqa: S608 - constante


# --- 4. registre des documents : aucun corps inattendu, même posé en SQL ---------------------------------------------


def register_mandate(base: PgTestDatabase) -> None:
    owner = Ed25519PrivateKey.generate()
    registry = mandate_registry(PgChainedStream(base.as_role("tia_control"), "document_registry", MANDATES))
    envelope = seal(mandate(), owner, "owner-2026", FACTORY_NOW - timedelta(hours=1))
    registry.register(envelope, {"owner-2026": owner.public_key()}, now=FACTORY_NOW)


def append_raw(base: PgTestDatabase, stream: str, body_json: str) -> None:
    """Insertion SQL d'administrateur, chaînée correctement, que ni le registre ni le typage ne voient."""
    with base.engine.begin() as connection:
        head = connection.execute(
            text("SELECT seq, hash FROM tia.document_registry WHERE stream = :s ORDER BY seq DESC LIMIT 1"),
            {"s": stream},
        ).one_or_none()
        seq, prev = (0, GENESIS) if head is None else (head.seq + 1, head.hash)
        connection.execute(
            text(
                "INSERT INTO tia.document_registry (stream, seq, prev_hash, hash, body_json) "
                "VALUES (:s, :q, :p, :h, :b)"
            ),
            {"s": stream, "q": seq, "p": prev, "h": record_hash(seq, prev, json.loads(body_json)), "b": body_json},
        )


def registry_state(base: PgTestDatabase) -> dict[str, ChainState | None]:
    api = Assembler(
        api_read.PgReadRepository(base.as_role(r.UI_ROLE)),
        FixedClock(NOW),
        lambda: DeclaredAccounts(Availability.NOT_DEPLOYED),
    )
    return {c.stream: c.state for c in api.integrity().chains if c.table == "document_registry"}


def visible_registry(base: PgTestDatabase) -> list[dict[str, Any]]:
    sql = f"SELECT * FROM tia.{r.UI_REGISTRY_VIEW} ORDER BY stream, seq"  # noqa: S608 - constante
    with base.as_role(r.UI_ROLE).connect() as connection:
        return [dict(row) for row in connection.execute(text(sql)).mappings()]


def test_a_mandate_with_a_qualified_guardian_version_reaches_the_ui(pg_db: PgTestDatabase) -> None:
    """ADR 0051 : la clé ``qualified_ea_version`` est admise par la vue ; sans elle le corps serait retenu."""
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as base:
        owner = Ed25519PrivateKey.generate()
        registry = mandate_registry(PgChainedStream(base.as_role("tia_control"), "document_registry", MANDATES))
        document = mandate(guardian=GuardianRules(qualified_ea_version="0.3.0"))
        envelope = seal(document, owner, "owner-2026", FACTORY_NOW - timedelta(hours=1))
        registry.register(envelope, {"owner-2026": owner.public_key()}, now=FACTORY_NOW)
        (row,) = visible_registry(base)
        assert row["body_json"] is not None
        body = json.loads(row["body_json"])
        assert body["envelope"]["payload"]["guardian"]["qualified_ea_version"] == "0.3.0"
        assert registry_state(base) == {MANDATES: ChainState.VERIFIED}


def registry_view_state(engine: Engine) -> dict[str, Any]:
    sql = (
        "SELECT pg_get_viewdef(c.oid) AS definition, c.relacl::text AS acl, c.reloptions AS options, "
        "pg_get_userbyid(c.relowner) AS owner FROM pg_class AS c "
        "WHERE c.oid = 'tia.document_registry_redacted'::regclass"
    )
    with engine.connect() as connection:
        return dict(connection.execute(text(sql)).mappings().one())


def test_the_registry_view_migration_changes_the_view_and_nothing_else(pg_db: PgTestDatabase) -> None:
    """Montée, descente d'un cran, remontée : seule la définition change ; propriétaire, droits et options restent."""
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, environment_kind=EnvironmentKind.SIMULATION)
        at_head = registry_view_state(engine)
        migrate.downgrade(engine, "0022")
        before = registry_view_state(engine)
        migrate.upgrade(engine, environment_kind=EnvironmentKind.SIMULATION)
        again = registry_view_state(engine)
    assert "qualified_ea_version" in at_head["definition"]
    assert "qualified_ea_version" not in before["definition"]
    assert again == at_head
    for kept in ("acl", "options", "owner"):
        assert before[kept] == at_head[kept]
    assert at_head["options"] == ["security_barrier=true"]


def test_a_signed_mandate_is_still_verified_independently(pg_db: PgTestDatabase) -> None:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as base:
        register_mandate(base)
        assert registry_state(base) == {MANDATES: ChainState.VERIFIED}
        with base.engine.begin() as connection:  # altération d'administrateur qui garde une forme admise
            connection.execute(text("SET LOCAL session_replication_role = replica"))
            connection.execute(
                text("UPDATE tia.document_registry SET body_json = replace(body_json, :a, :b) WHERE stream = :s"),
                {"a": '"max_positions":2', "b": '"max_positions":9', "s": MANDATES},
            )
        assert registry_state(base) == {MANDATES: ChainState.BROKEN}


_UNLOCK = {"expected_login": 87654321, "expected_server": "Fictif-Serveur-7", "doc_type": "RealUnlockDocument"}


@pytest.mark.parametrize(
    "body_json",
    [
        json.dumps({"doc_type": "RealUnlockDocument", "envelope": {"doc_type": "RealUnlockDocument"}, "x": _UNLOCK}),
        json.dumps({"doc_type": "Mandate", "envelope": {"doc_type": "Mandate", "payload": _UNLOCK}}),
        json.dumps({"doc_type": "Mandate", "envelope": {"doc_type": "RealUnlockDocument"}, "doc_id": "87654321"}),
        json.dumps({"doc_type": "Mandate", "envelope": {"doc_type": "Mandate"}, "kind": "login 87654321"}),
        json.dumps({"doc_type": "Mandate", "envelope": {"doc_type": "Mandate"}, "reports": [[{"login": 87654321}]]}),
        json.dumps({"doc_type": "Mandate", "envelope": {"doc_type": "Mandate"}, "87654321": True}),
        json.dumps({"doc_type": "Mandate", "doc_id": "87654321"}),
        json.dumps({"doc_id": "87654321"}),
        json.dumps({"doc_type": "Mandate", "envelope": {"doc_type": "Mandate"}, "kind": "87654321" * 17}),
    ],
)
def test_an_unexpected_registry_body_never_reaches_the_ui(pg_db: PgTestDatabase, body_json: str) -> None:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as base:
        register_mandate(base)
        append_raw(base, MANDATES, body_json)
        rows = visible_registry(base)
        assert [row["body_json"] is None for row in rows] == [False, True]
        assert "87654321" not in repr(rows)
        assert "Fictif-Serveur" not in repr(rows)
        assert registry_state(base) == {MANDATES: ChainState.WITHHELD}  # jamais « vérifiée »


def test_a_duplicate_key_or_an_unexpected_stream_name_never_reaches_the_ui(pg_db: PgTestDatabase) -> None:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as base:
        valid = '"doc_type":"Mandate","envelope":{"doc_type":"Mandate"}'
        append_raw(base, MANDATES, '{"version":87654321,"version":1,' + valid + "}")
        for _ in range(2):  # deux flux de deux lignes : mêmes numéros de ligne, chaînes distinctes
            append_raw(base, "login-87654321", "{" + valid + "}")
            append_raw(base, "login-87654322", "{" + valid + "}")
        rows = visible_registry(base)
        assert "8765432" not in repr([{k: v for k, v in row.items() if "hash" not in k} for row in rows])
        assert registry_state(base) == {
            MANDATES: ChainState.VERIFIED,
            f"{r.UI_REGISTRY_UNEXPECTED_STREAM}-1": ChainState.WITHHELD,  # retenus, jamais « rompus » à tort
            f"{r.UI_REGISTRY_UNEXPECTED_STREAM}-2": ChainState.WITHHELD,
        }


@pytest.mark.parametrize("column", ["prev_hash", "hash"])
@pytest.mark.parametrize("value", ["login-87654321", "87654321", "A" * 64, "g" * 64, ""])
def test_the_base_refuses_anything_but_a_hash_even_without_triggers(
    db: PgTestDatabase, column: str, value: str
) -> None:
    """La vue rend ces deux colonnes telles quelles : c'est la contrainte de la 0001 qui les garde."""
    hashes = {"prev_hash": "a" * 64, "hash": "b" * 64, column: value}
    with pytest.raises(DBAPIError) as caught, db.engine.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        connection.execute(
            text(
                "INSERT INTO tia.document_registry (stream, seq, prev_hash, hash, body_json) "
                "VALUES ('control.mandates', 1, :prev_hash, :hash, '{}')"
            ),
            hashes,
        )
    assert getattr(caught.value.orig, "sqlstate", None) == "23514"


# --- 5. l'API sous tia_ui -------------------------------------------------------------------------------------------


def test_the_api_reads_its_four_responses_and_detects_a_broken_chain(pg_db: PgTestDatabase) -> None:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as base:
        ui = base.as_role(r.UI_ROLE)
        snapshot = account(captured_at=NOW, server_time=NOW, login=WITNESS_LOGIN, server=WITNESS_SERVER)
        assert check_startup(ui, snapshot.data_origin) is EnvironmentKind.SIMULATION
        ContractStore(base.as_role("tia_exec")).put(snapshot)
        stream = PgChainedStream(base.as_role("tia_control"), "audit_events", "control.test")
        for _ in range(3):
            stream.append(lambda records: {"n": len(records)})
        api = Assembler(
            api_read.PgReadRepository(ui), FixedClock(NOW), lambda: DeclaredAccounts(Availability.NOT_DEPLOYED)
        )
        with capture_logs() as logs:
            responses = (api.environment(), api.services(), api.integrity(), api.accounts())
        assert responses[0].meta.database is Availability.AVAILABLE
        assert responses[1].meta.database is Availability.AVAILABLE
        (seen,) = responses[3].accounts
        assert seen.snapshot.availability is Availability.AVAILABLE
        assert seen.snapshot.margin == "0"
        written = " ".join([*(response.model_dump_json() for response in responses), repr(logs)])
        for hidden in WITNESSES:
            assert hidden not in written

        def state() -> ChainState | None:
            (chain,) = [c for c in api.integrity().chains if c.stream == "control.test"]
            return chain.state

        assert state() is ChainState.VERIFIED
        with base.engine.begin() as connection:  # altération d'administrateur, déclencheurs suspendus
            connection.execute(text("SET LOCAL session_replication_role = replica"))
            connection.execute(
                text("UPDATE tia.audit_events SET body_json = :b WHERE stream = 'control.test' AND seq = 1"),
                {"b": '{"n":9}'},
            )
        assert state() is ChainState.BROKEN


def test_an_append_during_the_read_is_never_a_broken_chain(pg_db: PgTestDatabase) -> None:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as base:
        ui = base.as_role(r.UI_ROLE)
        stream = PgChainedStream(base.as_role("tia_control"), "audit_events", "control.test")
        stream.append(lambda records: {"n": len(records)})
        appended: list[int] = []

        def append_between(_c: Any, _cursor: Any, statement: str, *_rest: Any) -> None:
            if "GROUP BY stream" in statement and "tia.audit_events" in statement and not appended:
                appended.append(stream.append(lambda records: {"n": len(records)}).seq)

        event.listen(ui, "after_cursor_execute", append_between)
        try:
            api = Assembler(
                api_read.PgReadRepository(ui), FixedClock(NOW), lambda: DeclaredAccounts(Availability.NOT_DEPLOYED)
            )
            seen = [(c.state, c.records) for _ in range(2) for c in api.integrity().chains]
        finally:
            event.remove(ui, "after_cursor_execute", append_between)
        assert appended == [1]
        assert seen == [(ChainState.VERIFIED, 1), (ChainState.VERIFIED, 2)]


# Un service démarre seulement sur le couple (provenance du port, type de base) admis par ``environment_refusal`` :
# l'API lance ``SIMULATED`` (``--simulation``) ou la provenance de démo XM, jamais le réel (``plan_serve``). Les
# provenances XM sont nommées par ``XM_ORIGINS`` : l'étiquette de démo reste dans sa liste fermée (ADR 0034 § 5).
STARTUP_ACCEPTED = {
    EnvironmentKind.SIMULATION: frozenset({DataOrigin.SIMULATED}),
    EnvironmentKind.OPERATIONAL: XM_ORIGINS,
}


@pytest.mark.parametrize("kind", list(EnvironmentKind))
def test_the_api_tells_simulation_from_operational_with_two_columns_only(
    pg_db: PgTestDatabase, kind: EnvironmentKind
) -> None:
    """Le type de base se lit par ``kind`` et ``declared_at`` seulement : ni fonction, ni autre colonne, ni écriture."""
    with pg_db.child(kind=kind) as base:
        ui = base.as_role(r.UI_ROLE)
        with ui.connect() as connection:
            row = connection.execute(text("SELECT kind, declared_at FROM tia.environment")).one()
        assert row.kind == kind.value
        assert row.declared_at is not None
        for origin in DataOrigin:
            if origin in STARTUP_ACCEPTED[kind]:
                assert check_startup(ui, origin) is kind
            else:
                with pytest.raises(EnvironmentStartupRefusedError):
                    check_startup(ui, origin)
        view = Assembler(
            api_read.PgReadRepository(ui), FixedClock(NOW), lambda: DeclaredAccounts(Availability.NOT_DEPLOYED)
        ).environment()
        assert view.environment.availability is Availability.AVAILABLE
        assert view.environment.kind is kind
        assert view.environment.declared_at == row.declared_at
        # Base OPERATIONAL : la provenance attendue est XM et jamais le réel ; base SIMULATION : SIMULATED.
        assert view.environment.expected_data_origin in STARTUP_ACCEPTED[kind] - {DataOrigin.XM_REAL}
        assert len(STARTUP_ACCEPTED[kind] - {DataOrigin.XM_REAL}) == 1
        for sql in (
            "SELECT singleton FROM tia.environment",
            "SELECT * FROM tia.environment",
            "SELECT tia.environment_kind()",
            "UPDATE tia.environment SET declared_at = now()",
            "DELETE FROM tia.environment",
            "INSERT INTO tia.environment (kind) VALUES ('SIMULATION')",
        ):
            assert refusal(ui, sql) == "42501", sql


VIEW_WRITES = (
    "INSERT INTO tia.{view} DEFAULT VALUES",
    "UPDATE tia.{view} SET {column} = {column}",
    "DELETE FROM tia.{view}",
)


# Les trois vues de l'interface, écrites ici en toutes lettres et jamais lues dans le catalogue : une vue devenue
# modifiable fait échouer ce fichier au lieu de changer ce qu'il attend.
UI_NON_UPDATABLE_VIEWS = ("account_snapshot_latest", "document_registry_redacted", "queue_summary")
# Code d'une écriture par l'une d'elles, par instruction, constaté en CI sur PostgreSQL 16 (run 49585563651 sur
# ``f1dd79b``, puis vert sur ``67dfbe2``, run 49610069032) : la réécriture refuse avant le droit, avec 55000
# (``object_not_in_prerequisite_state``, « cannot insert into / update / delete from view »).
VIEW_INSERT_REFUSAL = "55000"
VIEW_UPDATE_REFUSAL = "55000"
VIEW_DELETE_REFUSAL = "55000"
VIEW_WRITE_REFUSALS = {"INSERT": VIEW_INSERT_REFUSAL, "UPDATE": VIEW_UPDATE_REFUSAL, "DELETE": VIEW_DELETE_REFUSAL}
# Les cinq colonnes du catalogue qui diraient qu'une écriture peut traverser la vue, d'elle-même ou par déclencheur.
VIEW_WRITABILITY_COLUMNS = (
    "is_updatable",
    "is_insertable_into",
    "is_trigger_updatable",
    "is_trigger_deletable",
    "is_trigger_insertable_into",
)


def expected_view_write_refusal(view: str, sql: str) -> str:
    """Code exact, fixé, d'une écriture par l'une des trois vues ; une vue hors de la liste fait échouer le test."""
    assert view in UI_NON_UPDATABLE_VIEWS, f"vue non classée : {view}"
    return VIEW_WRITE_REFUSALS[sql.split(maxsplit=1)[0]]


def test_the_ui_reads_exactly_the_three_fixed_views() -> None:
    assert sorted(r.UI_VIEW_COLUMNS) == sorted(UI_NON_UPDATABLE_VIEWS)


@pytest.mark.parametrize("view", UI_NON_UPDATABLE_VIEWS)
def test_the_catalog_says_no_write_can_cross_the_view(db: PgTestDatabase, view: str) -> None:
    with db.engine.connect() as connection:
        row = (
            connection.execute(
                text(
                    f"SELECT {', '.join(VIEW_WRITABILITY_COLUMNS)} FROM information_schema.views "  # noqa: S608 - constante
                    "WHERE table_schema = 'tia' AND table_name = :v"
                ),
                {"v": view},
            )
            .mappings()
            .one()
        )
    assert dict(row) == dict.fromkeys(VIEW_WRITABILITY_COLUMNS, "NO")


@pytest.mark.parametrize("view", UI_NON_UPDATABLE_VIEWS)
def test_an_insert_through_the_view_is_refused_on_its_own(db: PgTestDatabase, view: str) -> None:
    ui = db.as_role(r.UI_ROLE)
    assert refusal(ui, f"INSERT INTO tia.{view} DEFAULT VALUES") == VIEW_INSERT_REFUSAL


@pytest.mark.parametrize("view", UI_NON_UPDATABLE_VIEWS)
def test_no_rule_and_no_trigger_can_write_through_the_view(db: PgTestDatabase, view: str) -> None:
    """Seule la règle ``_RETURN`` d'une vue (lecture) existe ; aucun déclencheur, ``INSTEAD OF`` compris."""
    with db.engine.connect() as connection:
        rules = connection.execute(
            text(
                "SELECT rw.rulename, rw.ev_type FROM pg_rewrite rw "
                "JOIN pg_class c ON c.oid = rw.ev_class JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'tia' AND c.relname = :v ORDER BY rw.rulename"
            ),
            {"v": view},
        ).all()
        triggers = connection.execute(
            text(
                "SELECT count(*) FROM pg_trigger t "
                "JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'tia' AND c.relname = :v"
            ),
            {"v": view},
        ).scalar_one()
    assert [(name, str(event)) for name, event in rules] == [("_RETURN", "1")]
    assert triggers == 0


@pytest.mark.parametrize("view", sorted(r.UI_VIEW_COLUMNS))
@pytest.mark.parametrize("write", VIEW_WRITES)
def test_no_view_can_be_written_by_the_ui(db: PgTestDatabase, view: str, write: str) -> None:
    """Écriture refusée par chaque vue, et aucun droit d'écriture sur la vue, quelle que soit sa forme."""
    ui = db.as_role(r.UI_ROLE)
    sql = write.format(view=view, column=r.UI_VIEW_COLUMNS[view][0])
    assert refusal(ui, sql) == expected_view_write_refusal(view, sql)
    with ui.connect() as connection:
        held = connection.execute(
            text(
                "SELECT has_table_privilege(current_user, :v, 'INSERT, UPDATE, DELETE, TRUNCATE') "
                "OR has_any_column_privilege(current_user, :v, 'INSERT, UPDATE')"
            ),
            {"v": f"tia.{view}"},
        ).scalar_one()
    assert held is False


@pytest.mark.parametrize("view", sorted(r.UI_VIEW_COLUMNS))
def test_a_view_postgresql_could_write_is_closed_by_the_right_itself(db: PgTestDatabase, view: str) -> None:
    """Une vue simple serait modifiable d'elle-même, et seul le droit (42501) l'arrêterait.

    Les trois vues ne le sont pas : le code attendu est fixé à 55000, si bien qu'une vue devenue modifiable fait
    échouer ce test au lieu de déplacer l'attente vers 42501.
    """
    sql = f"DELETE FROM tia.{view}"  # noqa: S608 - constante
    assert refusal(db.as_role(r.UI_ROLE), sql) == expected_view_write_refusal(view, sql) == VIEW_DELETE_REFUSAL


@pytest.mark.parametrize("table", r.UI_IDENTITY_TABLES)
def test_the_identity_tables_behind_the_views_are_closed_column_by_column(db: PgTestDatabase, table: str) -> None:
    """Chaque colonne d'une table d'identité est refusée à ``tia_ui``, une à une, même celles que la vue expose."""
    with db.engine.connect() as connection:
        columns = connection.execute(
            text(
                "SELECT attname FROM pg_attribute WHERE attrelid = to_regclass(:t) AND attnum > 0 AND NOT attisdropped"
            ),
            {"t": f"tia.{table}"},
        ).scalars()
        names = sorted(str(name) for name in columns)
    assert names
    ui = db.as_role(r.UI_ROLE)
    for column in names:
        assert refusal(ui, f'SELECT "{column}" FROM tia.{table}') == "42501", column  # noqa: S608 - catalogue


# --- 6. migration ---------------------------------------------------------------------------------------------------


_IDENTITY_PREFIXES = tuple(f"tia.{table}{sep}" for table in r.UI_IDENTITY_TABLES for sep in (".", ":"))


def without_identity_tables(rights: dict[str, set[str]]) -> dict[str, set[str]]:
    return {kind: {x for x in values if not x.startswith(_IDENTITY_PREFIXES)} for kind, values in rights.items()}


def identity_rights(rights: dict[str, set[str]]) -> set[str]:
    return {x for values in rights.values() for x in values if x.startswith(_IDENTITY_PREFIXES)}


def test_down_restores_the_previous_rights_except_the_identity_tables(pg_db: PgTestDatabase) -> None:
    """Tables vides : la descente passe, mais ne rend jamais la lecture brute du numéro ni du serveur."""
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, PREVIOUS, environment_kind=EnvironmentKind.SIMULATION)
        before = effective_rights(engine)
        assert "tia.deals.login:SELECT" in before["columns"]  # l'écart que cette migration ferme
        assert {f"tia.{table}:SELECT" for table in r.UI_IDENTITY_TABLES} <= before["tables"]
        migrate.upgrade(engine, REVISION)
        reduced = effective_rights(engine)
        assert reduced != before
        migrate.downgrade(engine, PREVIOUS)
        after = effective_rights(engine)
        assert after == without_identity_tables(before)
        assert identity_rights(after) == set()
        assert role_settings(engine) == set()
        migrate.upgrade(engine, REVISION)
        assert effective_rights(engine) == reduced


def _deal() -> DealRecord:
    return DealRecord(
        record_id=uuid4(),
        recorded_at=NOW,
        account_ref="xm-demo-a",
        mode=TradingMode.DEMO,
        login=WITNESS_LOGIN,
        server=WITNESS_SERVER,
        deal_ticket=1,
        kind=DealKind.BALANCE,
        kind_raw=2,
        entry=DealEntry.NONE,
        reason=DealReason.CLIENT,
        reason_raw=0,
        origin=ExecutionOrigin.MANUAL,
        currency="USD",
        executed_at=NOW,
        time_msc=1,
        data_origin=DataOrigin.SIMULATED,
    )


IDENTITY_ROWS: dict[str, Callable[[], ContractModel]] = {
    "account_snapshots": lambda: account(login=WITNESS_LOGIN, server=WITNESS_SERVER),
    "deals": _deal,
    "order_commands": lambda: command(expected_login=WITNESS_LOGIN, expected_server=WITNESS_SERVER),
    "management_commands": lambda: management(expected_login=WITNESS_LOGIN, expected_server=WITNESS_SERVER),
    "symbol_specs": lambda: symbol_spec(server=WITNESS_SERVER),
}


def test_every_identity_table_has_a_witness_row() -> None:
    assert tuple(IDENTITY_ROWS) == r.UI_IDENTITY_TABLES


def put_identity_row(engine: Engine, table: str) -> None:
    """Ligne témoin posée par l'administrateur, déclencheurs et clés étrangères suspendus : seule sa présence compte."""
    with engine.begin() as connection:
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        ContractStore(engine).put(IDENTITY_ROWS[table](), connection=connection)
        assert connection.execute(text(f"SELECT count(*) FROM tia.{table}")).scalar_one() == 1  # noqa: S608


@pytest.mark.parametrize("table", r.UI_IDENTITY_TABLES)
def test_the_downgrade_refuses_while_a_table_holds_an_account_identity(pg_db: PgTestDatabase, table: str) -> None:
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, REVISION, environment_kind=EnvironmentKind.SIMULATION)
        reduced, settings = effective_rights(engine), role_settings(engine)
        put_identity_row(engine, table)
        with pytest.raises(DBAPIError) as caught:
            migrate.downgrade(engine, PREVIOUS)
        assert getattr(caught.value.orig, "sqlstate", None) == "55000"
        message = str(caught.value.orig)
        assert f"refusée : la table tia.{table} contient des lignes" in message
        for hidden in WITNESSES:
            assert hidden not in message
        assert migrate.current_revision(engine) == REVISION
        assert effective_rights(engine) == reduced  # rien n'a bougé
        assert role_settings(engine) == settings


def wait_for_a_lock_wait(engine: Engine, timeout_seconds: float = 20) -> bool:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        with engine.connect() as connection:
            waiting = connection.execute(
                text(
                    "SELECT count(*) FROM pg_stat_activity "
                    "WHERE datname = current_database() AND wait_event_type = 'Lock'"
                )
            ).scalar_one()
        if waiting:
            return True
        time.sleep(0.05)
    return False


def test_an_insert_in_flight_makes_the_downgrade_wait_then_refuse(pg_db: PgTestDatabase) -> None:
    """Une photographie non validée retient la descente sur son verrou ; validée, la descente la voit et refuse."""
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, REVISION, environment_kind=EnvironmentKind.SIMULATION)
        outcome: list[BaseException | None] = []

        def downgrade() -> None:
            try:
                migrate.downgrade(engine, PREVIOUS)
            except DBAPIError as error:
                outcome.append(error)
            else:
                outcome.append(None)

        with engine.connect() as writer:
            transaction = writer.begin()
            ContractStore(engine).put(IDENTITY_ROWS["account_snapshots"](), connection=writer)
            worker = threading.Thread(target=downgrade)
            worker.start()
            try:
                assert wait_for_a_lock_wait(engine)
                assert not outcome  # la descente attend
            finally:
                transaction.commit()
                worker.join(timeout=30)
        assert not worker.is_alive()
        (error,) = outcome
        assert isinstance(error, DBAPIError)
        assert "la table tia.account_snapshots contient des lignes" in str(error.orig)
        assert migrate.current_revision(engine) == REVISION


@pytest.mark.parametrize(
    ("grant", "named"),
    [
        ("GRANT SELECT (detail) ON tia.service_states TO PUBLIC", "lecture en trop tia.service_states.detail"),
        ("GRANT SELECT (login) ON tia.deals TO PUBLIC", "lecture en trop tia.deals.login"),
        ("GRANT SELECT ON tia.server_clock TO PUBLIC", "table tia.server_clock"),
        ("GRANT UPDATE (status) ON tia.service_states TO PUBLIC", "écriture tia.service_states.status"),
        (
            "GRANT USAGE ON SEQUENCE tia.queue_messages_message_id_seq TO PUBLIC",
            "table tia.queue_messages_message_id_seq",
        ),
        ("GRANT EXECUTE ON FUNCTION tia.environment_kind() TO PUBLIC", "fonction tia.environment_kind()"),
        ("GRANT USAGE ON SCHEMA lab TO PUBLIC", "schéma lab"),
        *(
            (f"GRANT SELECT (payload_sha256) ON tia.{table} TO PUBLIC", f"lecture en trop tia.{table}.payload_sha256")
            for table in r.UI_IDENTITY_TABLES
        ),
    ],
)
def test_the_guard_cancels_the_migration_on_any_surviving_right(pg_db: PgTestDatabase, grant: str, named: str) -> None:
    """Droit reçu par ``PUBLIC`` : retirer les droits nominatifs ne suffit pas, la garde doit tout annuler."""
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, PREVIOUS, environment_kind=EnvironmentKind.SIMULATION)
        with engine.begin() as connection:
            connection.execute(text(grant))
        with pytest.raises(DBAPIError) as caught:
            migrate.upgrade(engine, REVISION)
        assert named in str(caught.value.orig)
        assert migrate.current_revision(engine) == PREVIOUS
        assert role_settings(engine) == set()
