"""Échec d'écriture du journal des appels ou des coûts : un statut fermé, jamais une exception ; le montant inscrit au
grand livre reste compté ; aucun nouvel appel ne part tant que la passerelle n'a pas été redémarrée."""

from __future__ import annotations

from uuid import uuid4

import pytest
from structlog.testing import capture_logs

from tests.unit.test_models_gateway import DAY, OK_COST, OPEN_TEST_GATE, Harness, _InterruptedError, request
from traderia.core.contracts.models import ModelCallRecord, ModelRequest
from traderia.core.contracts.portfolio import CostEntry
from traderia.models_gateway.budget import BudgetScope, SpendBound
from traderia.models_gateway.gateway import ModelGateway
from traderia.models_gateway.providers.base import PreparedCall, ProviderResult, ProviderTimeoutError

pytestmark = pytest.mark.unit

DETAIL = "détail-qui-ne-doit-jamais-sortir"


class FailingCallSink:
    def __init__(self) -> None:
        self.tried = 0

    def record_call(self, record: ModelCallRecord) -> None:
        self.tried += 1
        raise RuntimeError(DETAIL)


class FailingCostSink:
    def record_cost(self, entry: CostEntry) -> None:
        raise RuntimeError(DETAIL)


class GateThatLetsAnotherCallFail:
    """À la première demande, laisse passer un autre appel, dont le journal échouera, puis admet."""

    def __init__(self, other: ModelRequest) -> None:
        self.other, self.done = other, False
        self.gateway: ModelGateway | None = None

    def authorize(self, scope: BudgetScope) -> SpendBound | str:
        if not self.done:
            self.done = True
            assert self.gateway is not None
            self.gateway.complete(self.other)
        return OPEN_TEST_GATE.authorize(scope)

    def admit(self, scope: BudgetScope) -> str | None:
        return None


def broken_calls() -> Harness:
    harness = Harness()
    harness.gateway = harness.build(call_sink=FailingCallSink())
    return harness


def test_a_call_that_cannot_be_journaled_is_a_closed_status_and_stays_counted() -> None:
    h, req = broken_calls(), request()
    with capture_logs() as logs:
        response = h.gateway.complete(req)
    assert response.status == "PROVIDER_ERROR" and response.error.startswith("journal des appels en échec")
    assert response.content == "" and response.parsed is None and h.archive.get(req.request_id) is None
    assert response.cost_usd == OK_COST and h.spent("global", DAY) == OK_COST
    assert h.ledger.pending_reservations() == 0
    assert DETAIL not in response.error and DETAIL not in str(logs)
    assert [e["error_type"] for e in logs if e["event"] == "model_journal_unwritten"] == ["RuntimeError"]


def test_a_cost_that_cannot_be_written_is_a_closed_status_too() -> None:
    h = Harness()
    h.gateway = h.build(cost_sink=FailingCostSink())
    response = h.gateway.complete(request())
    assert response.status == "PROVIDER_ERROR" and response.error.startswith("journal des appels en échec")
    assert response.cost_usd == OK_COST and h.spent("global", DAY) == OK_COST and len(h.calls.records) == 1


def test_no_new_call_leaves_after_a_failed_write() -> None:
    h = broken_calls()
    h.gateway.complete(request())
    later = request()
    response = h.gateway.complete(later)
    assert response.status == "PROVIDER_ERROR" and response.error.startswith("journal des appels en échec")
    assert "redémarr" in response.error
    assert h.fake.calls_for(str(later.request_id)) == 0 and response.cost_usd == 0 and response.attempts == 0
    assert h.spent("global", DAY) == OK_COST and h.ledger.pending_reservations() == 0


def test_the_same_request_is_not_sent_again_after_a_failed_write() -> None:
    h, req = broken_calls(), request()
    first = h.gateway.complete(req)
    assert h.gateway.complete(req) is first and h.fake.calls_for(str(req.request_id)) == 1


def test_a_failed_write_stops_the_retries() -> None:
    h, req = broken_calls(), request(allow_fallback=False)
    h.fake.script("fake/primary", ProviderTimeoutError("timeout"), ProviderTimeoutError("timeout"))
    response = h.gateway.complete(req)
    assert response.status == "PROVIDER_ERROR" and response.error.startswith("journal des appels en échec")
    assert h.fake.calls_for(str(req.request_id)) == 1 and h.sleeps == []


def test_a_refusal_that_cannot_be_journaled_keeps_its_status_and_blocks_the_next_call() -> None:
    h = broken_calls()
    refused = h.gateway.complete(request(data_classes=("ACCOUNT_STATE",)))
    assert refused.status == "DATA_CLASS_REFUSED"
    later = request()
    assert h.gateway.complete(later).error.startswith("journal des appels en échec")
    assert h.fake.calls_for(str(later.request_id)) == 0


def test_a_call_already_under_way_sends_nothing_once_the_journal_has_failed() -> None:
    """La requête a passé l'entrée avant l'échec : elle s'arrête à l'envoi, et sa réservation est libérée."""
    h, inner, outer = Harness(), request(), request()
    gate = GateThatLetsAnotherCallFail(inner)
    h.gateway = h.build(call_sink=FailingCallSink(), spend_gate=gate)
    gate.gateway = h.gateway
    response = h.gateway.complete(outer)
    assert response.status == "PROVIDER_ERROR" and response.error.startswith("journal des appels en échec")
    assert h.fake.calls_for(str(inner.request_id)) == 1 and h.fake.calls_for(str(outer.request_id)) == 0
    assert h.spent("global", DAY) == OK_COST and h.ledger.pending_reservations() == 0


def test_an_interruption_still_propagates_when_the_journal_fails() -> None:
    h = broken_calls()

    def interrupted(_: PreparedCall) -> ProviderResult:
        raise _InterruptedError

    h.fake.script("fake/primary", interrupted)
    with pytest.raises(_InterruptedError):
        h.gateway.complete(request(request_id=uuid4()))
    later = request()
    assert h.gateway.complete(later).error.startswith("journal des appels en échec")
    assert h.ledger.pending_reservations() == 0
