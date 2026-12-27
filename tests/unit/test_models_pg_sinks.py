"""Écrivains PostgreSQL du journal des appels et des coûts, sans base : les colonnes écrites sont comparées au texte des
migrations, et ce qui part vers la base ne contient ni clé, ni consigne, ni réponse.

La preuve sur une vraie base est dans ``tests/integration/test_model_sinks.py`` (CI).
"""

from __future__ import annotations

import hashlib
import importlib
import re
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from structlog.testing import capture_logs

from tests.unit.test_models_gateway import KEY_NAME, KEY_VALUE, Harness, entry, request
from traderia.core.contracts.models import ModelRequest
from traderia.core.ids import uuid7
from traderia.models_gateway.pg_sinks import PostgresCallSink, PostgresCostSink, SinkConflictError

pytestmark = pytest.mark.unit

VERSIONS = "traderia.storage.db.migrations.versions"
INITIAL = importlib.import_module(f"{VERSIONS}.0001_initial_schema")
BUDGETS = importlib.import_module(f"{VERSIONS}.0008_model_budgets")
COLUMN = re.compile(r"(?:\(\n?|,)\s*([a-z][a-z_0-9]*) (?:uuid|integer|text|boolean|timestamptz|numeric|char\(64\))")


def columns_of(table: str, ddls: Any) -> set[str]:
    (ddl,) = [d for d in ddls if d.startswith(f"CREATE TABLE tia.{table} (")]
    return set(COLUMN.findall(ddl))


class Result:
    def __init__(self, rowcount: int, stored: str | None) -> None:
        self.rowcount, self._stored = rowcount, stored

    def scalar_one_or_none(self) -> str | None:
        return self._stored


class Database:
    """Faux moteur : note chaque instruction. ``rowcount`` à 0 imite une clé déjà présente."""

    def __init__(self, rowcount: int = 1, stored: str | None = None) -> None:
        self.rowcount, self.stored = rowcount, stored
        self.statements: list[tuple[str, dict[str, Any]]] = []

    @contextmanager
    def begin(self) -> Iterator[Database]:
        yield self

    def execute(self, statement: Any, values: dict[str, Any]) -> Result:
        self.statements.append((str(statement), values))
        return Result(self.rowcount, self.stored)

    def inserted(self, table: str) -> list[dict[str, Any]]:
        return [v for sql, v in self.statements if sql.startswith(f"INSERT INTO tia.{table} ")]


def run_one_call(database: Database, **over: Any) -> None:
    remote = entry("anthropic/claude-test", endpoint_family="anthropic", secret_ref=KEY_NAME)  # porte une clé de test
    caps = {"trader-b": Decimal("1")}
    harness = Harness(entries=(remote,), secrets={KEY_NAME: KEY_VALUE}, per_experiment=caps)
    harness.gateway = harness.build(
        call_sink=PostgresCallSink(database),  # type: ignore[arg-type]
        cost_sink=PostgresCostSink(database),  # type: ignore[arg-type]
    )
    assert harness.gateway.complete(request(**over)).status == "OK"


def refused_by_a_conflict(harness: Harness, asked: ModelRequest) -> bool:
    """La passerelle rend un statut fermé et journalise le seul type du conflit."""
    with capture_logs() as logs:
        response = harness.gateway.complete(asked)
    kinds = [e["error_type"] for e in logs if e["event"] == "model_journal_unwritten"]
    return response.status == "PROVIDER_ERROR" and set(kinds) == {SinkConflictError.__name__}


def listed(sql: str) -> list[str]:
    return [name.strip() for name in sql[sql.index("(") + 1 : sql.index(")")].split(",")]


def test_the_written_columns_are_those_of_the_migrations() -> None:
    database = Database()
    run_one_call(database, experiment_id="trader-b")
    (call_sql, call), (cost_sql, cost) = database.statements
    calls = columns_of("model_calls", BUDGETS.TABLES)
    costs = columns_of("costs", INITIAL.TABLES) | set(re.findall(r"ADD COLUMN ([a-z_]+)", BUDGETS.COSTS_UP))
    assert {"call_id", "billing", "payload_sha256", "recorded_at"} <= calls
    assert {"cost_id", "amount_usd", "payload_sha256", "model_call_id", "recorded_at"} <= costs
    assert set(listed(call_sql)) == set(call) == calls - {"recorded_at"}  # l'heure vient de la base
    assert set(listed(cost_sql)) == set(cost) == costs - {"recorded_at"}


def test_the_payload_is_canonical_and_carries_its_own_digest() -> None:
    database = Database()
    run_one_call(database)
    for _, values in database.statements:
        assert values["payload_sha256"] == hashlib.sha256(values["payload"].encode("utf-8")).hexdigest()
    (call,), (cost,) = database.inserted("model_calls"), database.inserted("costs")
    assert cost["model_call_id"] == call["call_id"] and cost["amount_usd"] == call["cost_usd"] > 0
    assert call["data_origin"] == "SIMULATED" and cost["scope"] == "SHARED" and cost["category"] == "AI_MODEL"


def test_a_laboratory_cost_names_its_experiment_column() -> None:
    database, experiment = Database(), uuid7()
    harness = Harness(entries=(entry(allowed_roles=("RESEARCH",)),))
    harness.ledger.register_lab_experiment(experiment, harness.ledger.spent(("lab", str(experiment))) + 1)
    harness.gateway = harness.build(
        call_sink=PostgresCallSink(database),  # type: ignore[arg-type]
        cost_sink=PostgresCostSink(database),  # type: ignore[arg-type]
    )
    assert harness.gateway.complete(request(role="RESEARCH", lab_experiment_id=experiment)).status == "OK"
    (cost,) = database.inserted("costs")
    assert cost["scope"] == "LAB_EXPERIMENT" and cost["lab_experiment_id"] == experiment


def test_neither_the_key_nor_any_text_reaches_the_database() -> None:
    database = Database()
    run_one_call(database)
    written = repr(database.statements)
    for text in (KEY_VALUE, "Tu es un analyste.", "ABSTAIN"):
        assert text not in written


def test_the_same_call_written_again_changes_nothing() -> None:
    first = Database()
    run_one_call(first)
    (values,) = first.inserted("model_calls")
    again = Database(rowcount=0, stored=values["payload_sha256"])
    harness = Harness()
    harness.gateway = harness.build(call_sink=PostgresCallSink(again))  # type: ignore[arg-type]
    other = Database(rowcount=0, stored="0" * 64)
    harness_other = Harness()
    harness_other.gateway = harness_other.build(call_sink=PostgresCallSink(other))  # type: ignore[arg-type]
    assert refused_by_a_conflict(harness_other, request(request_id=uuid4()))


def test_a_cost_already_present_is_reported() -> None:
    database = Database(rowcount=0)
    harness = Harness()
    harness.gateway = harness.build(cost_sink=PostgresCostSink(database))  # type: ignore[arg-type]
    assert refused_by_a_conflict(harness, request())
