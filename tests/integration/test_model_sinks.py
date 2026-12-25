"""Journal des appels et des coûts d'IA sur une vraie base, sous le rôle ``tia_models`` (migration 0008).

La passerelle écrit avec un fournisseur factice : aucun réseau, aucune dépense, montants fictifs.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import text

from tests.pg_support import PgTestDatabase
from tests.unit.test_models_gateway import Harness, request
from traderia.core.provenance import EnvironmentKind
from traderia.models_gateway.pg_sinks import PostgresCallSink, PostgresCostSink, SinkConflictError
from traderia.models_gateway.sinks import InMemoryCallSink, InMemoryCostSink
from traderia.storage.db import roles as r

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module", params=[EnvironmentKind.SIMULATION, EnvironmentKind.OPERATIONAL], ids=str)
def db(pg_db: PgTestDatabase, request: pytest.FixtureRequest) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=request.param) as database:  # le journal des appels ne dépend pas du type de base
        yield database


def journal() -> tuple[InMemoryCallSink, InMemoryCostSink]:
    """Un appel réel de la passerelle, gardé en mémoire pour être écrit ensuite."""
    harness = Harness(per_experiment={"trader-b": Decimal("1")})  # une expérience sans plafond est refusée
    assert harness.gateway.complete(request(experiment_id="trader-b")).status == "OK"
    return harness.calls, harness.costs


def test_a_call_and_its_cost_are_written_under_the_models_role(db: PgTestDatabase) -> None:
    calls, costs = journal()
    (record,), (cost,) = calls.records, costs.entries
    engine = db.as_role(r.MODEL_SERVICE_ROLE)
    PostgresCallSink(engine).record_call(record)
    PostgresCostSink(engine).record_cost(cost)
    with db.engine.connect() as connection:
        call = connection.execute(
            text("SELECT payload_sha256, cost_usd, recorded_at FROM tia.model_calls WHERE call_id = :id"),
            {"id": record.call_id},
        ).one()
        stored = connection.execute(
            text(
                "SELECT amount_usd, model_call_id, encode(sha256(convert_to(payload, 'UTF8')), 'hex') = payload_sha256 "
                "AS sound FROM tia.costs WHERE cost_id = :id"
            ),
            {"id": cost.cost_id},
        ).one()
    assert call.cost_usd == record.cost_usd and call.recorded_at is not None
    assert stored.amount_usd == cost.amount_usd and stored.model_call_id == record.call_id and stored.sound


def test_nothing_is_overwritten(db: PgTestDatabase) -> None:
    calls, costs = journal()
    (record,), (cost,) = calls.records, costs.entries
    engine = db.as_role(r.MODEL_SERVICE_ROLE)
    sink = PostgresCallSink(engine)
    sink.record_call(record)
    sink.record_call(record)  # à l'identique : sans effet
    with pytest.raises(SinkConflictError):
        sink.record_call(record.model_copy(update={"request_id": uuid4()}))
    PostgresCostSink(engine).record_cost(cost)
    with pytest.raises(SinkConflictError):
        PostgresCostSink(engine).record_cost(cost)


def test_the_gateway_writes_through_the_sinks(db: PgTestDatabase) -> None:
    engine = db.as_role(r.MODEL_SERVICE_ROLE)
    harness = Harness()
    harness.gateway = harness.build(call_sink=PostgresCallSink(engine), cost_sink=PostgresCostSink(engine))
    asked = request()
    assert harness.gateway.complete(asked).status == "OK"
    with db.engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT c.status, k.amount_usd FROM tia.model_calls AS c JOIN tia.costs AS k "
                "ON k.model_call_id = c.call_id WHERE c.request_id = :id"
            ),
            {"id": asked.request_id},
        ).one()
    assert row.status == "OK" and row.amount_usd > 0
