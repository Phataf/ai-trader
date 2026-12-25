"""Chemins où un second appel payant pouvait encore partir après un échec d'écriture : régularisation du grand livre,
ligne de journal impossible à construire, verrou lu trop tôt. Ni réservation libérée à tort, ni second envoi."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.unit.test_models_gateway import (
    DAY,
    OK,
    OK_COST,
    OPEN_TEST_GATE,
    RESERVATION,
    Harness,
    _InterruptedError,
    entry,
    request,
)
from tests.unit.test_models_journal_failure import DETAIL, FailingCallSink
from traderia.core.contracts.models import Billing, ModelCallRecord, ModelRequest
from traderia.models_gateway.budget import (
    BudgetKey,
    BudgetScope,
    InMemoryBudgetLedger,
    ReservationRefused,
    SpendBound,
)
from traderia.models_gateway.gateway import ModelGateway
from traderia.models_gateway.providers.base import PreparedCall, ProviderResult

pytestmark = pytest.mark.unit

LEDGER = "grand livre en échec"
JOURNAL = "journal des appels en échec"


class BrokenSettle:
    """Grand livre en mémoire dont la première régularisation échoue, comme une base coupée."""

    def __init__(self, inner: InMemoryBudgetLedger) -> None:
        self.inner, self.failures = inner, 1

    @property
    def durable(self) -> bool:
        return self.inner.durable

    def register_lab_experiment(self, lab_experiment_id: UUID, cap: Decimal) -> None:
        self.inner.register_lab_experiment(lab_experiment_id, cap)

    def reserve(
        self, reservation_id: UUID, scope: BudgetScope, amount: Decimal, bound: SpendBound | None = None
    ) -> ReservationRefused | None:
        return self.inner.reserve(reservation_id, scope, amount, bound)

    def settle(self, reservation_id: UUID, actual: Decimal, billing: Billing = "BILLED") -> None:
        if self.failures:
            self.failures -= 1
            raise RuntimeError(DETAIL)
        self.inner.settle(reservation_id, actual, billing)

    def committed(self, key: BudgetKey) -> Decimal:
        return self.inner.committed(key)


class ScriptedGate:
    """Porte d'essai : ``on_second`` s'exécute à la seconde demande, celle de l'envoi ; ``refuse`` la refuse."""

    def __init__(self, on_second: Any = None, refuse: bool = False) -> None:
        self.asked, self.on_second, self.refuse = 0, on_second, refuse

    def authorize(self, scope: BudgetScope) -> SpendBound | str:
        self.asked += 1
        if self.asked == 2:
            if self.on_second is not None:
                self.on_second()
            if self.refuse:
                return "autorisation fictive révoquée"
        return OPEN_TEST_GATE.authorize(scope)

    def admit(self, scope: BudgetScope) -> str | None:
        return None


def broken_ledger(**over: Any) -> Harness:
    harness = Harness()
    harness.gateway = harness.build(ledger=BrokenSettle(harness.ledger), **over)
    return harness


def engaged(h: Harness) -> Decimal:
    return h.ledger.committed(("global", DAY))


def blocked_next(h: Harness, reason: str) -> None:
    later = request()
    response = h.gateway.complete(later)
    assert response.status == "PROVIDER_ERROR" and response.error.startswith(reason)
    assert h.fake.calls_for(str(later.request_id)) == 0


# --- régularisation du grand livre ------------------------------------------------------------------------------------


def test_a_settle_that_fails_after_the_send_is_a_closed_status_and_the_call_never_leaves_twice() -> None:
    h, req = broken_ledger(), request()
    with capture_logs() as logs:
        first = h.gateway.complete(req)
    assert first.status == "PROVIDER_ERROR" and first.error.startswith(LEDGER)
    assert first.content == "" and h.archive.get(req.request_id) is None
    assert h.gateway.complete(req) is first and h.fake.calls_for(str(req.request_id)) == 1
    assert h.ledger.pending_reservations() == 1 and engaged(h) == RESERVATION  # jamais libérée
    assert [r.billing for r in h.calls.records] == ["BILLED"]
    (event,) = [e for e in logs if e["event"] == "model_ledger_unsettled"]
    assert event["error_type"] == "RuntimeError" and DETAIL not in str(logs)
    blocked_next(h, LEDGER)


def test_a_settle_that_fails_on_a_refusal_at_send_keeps_the_refusal_and_blocks() -> None:
    h, req = broken_ledger(spend_gate=ScriptedGate(refuse=True)), request()
    response = h.gateway.complete(req)
    assert response.status == "BUDGET_REFUSED" and h.fake.calls_for(str(req.request_id)) == 0
    assert h.ledger.pending_reservations() == 1 and engaged(h) == RESERVATION
    blocked_next(h, LEDGER)


def test_a_settle_that_fails_does_not_replace_an_interruption() -> None:
    h = broken_ledger()

    def interrupted(_: PreparedCall) -> ProviderResult:
        raise _InterruptedError

    h.fake.script("fake/primary", interrupted)
    with pytest.raises(_InterruptedError):
        h.gateway.complete(request())
    assert h.ledger.pending_reservations() == 1
    blocked_next(h, LEDGER)


# --- ligne de journal ou coût impossibles à construire ----------------------------------------------------------------


@pytest.mark.parametrize(
    "unreadable",
    [{"provider_model_id": "modele inattendu (v2)"}, {"text": "\ud800"}],
    ids=["model-name", "surrogate-text"],
)
def test_a_journal_line_that_cannot_be_built_is_a_closed_status(unreadable: dict[str, Any]) -> None:
    h, req = Harness(), request()
    h.fake.script("fake/primary", replace(OK, **unreadable))
    with capture_logs() as logs:
        first = h.gateway.complete(req)
    assert first.status == "PROVIDER_ERROR" and first.error.startswith(JOURNAL)
    assert h.gateway.complete(req) is first and h.fake.calls_for(str(req.request_id)) == 1
    assert h.ledger.pending_reservations() == 0 and engaged(h) == OK_COST
    assert "modele inattendu" not in str(logs) and "modele inattendu" not in first.error
    blocked_next(h, JOURNAL)


def test_a_cost_that_cannot_be_computed_charges_the_whole_reservation() -> None:
    h, req = Harness(), request()
    h.fake.script("fake/primary", replace(OK, input_tokens=10**40))
    first = h.gateway.complete(req)
    assert first.status == "PROVIDER_ERROR" and first.error.startswith(JOURNAL)
    assert h.gateway.complete(req) is first and h.fake.calls_for(str(req.request_id)) == 1
    assert h.ledger.pending_reservations() == 0 and engaged(h) == RESERVATION
    assert first.cost_usd == RESERVATION
    assert [r.billing for r in h.calls.records] == ["UNCERTAIN"]
    blocked_next(h, JOURNAL)


# --- verrou et appels simultanés --------------------------------------------------------------------------------------


def test_a_failure_during_the_last_check_stops_the_call_before_it_leaves() -> None:
    h, inner, outer = Harness(), request(), request()
    gate = ScriptedGate()
    h.gateway = h.build(call_sink=FailingCallSink(), spend_gate=gate)
    gateway: ModelGateway = h.gateway
    gate.on_second = lambda: gateway.complete(inner)
    response = h.gateway.complete(outer)
    assert response.status == "PROVIDER_ERROR" and response.error.startswith(JOURNAL)
    assert h.fake.calls_for(str(inner.request_id)) == 1 and h.fake.calls_for(str(outer.request_id)) == 0
    assert h.ledger.pending_reservations() == 0 and engaged(h) == OK_COST


class SinkFailingFor:
    def __init__(self, inner: Any, bad: ModelRequest) -> None:
        self.inner, self.bad = inner, bad

    def record_call(self, record: ModelCallRecord) -> None:
        if record.request_id == self.bad.request_id:
            raise RuntimeError(DETAIL)
        self.inner.record_call(record)


def test_another_calls_failure_does_not_hide_an_answer_that_was_journaled() -> None:
    h, slow, bad = Harness(entries=(entry(),)), request(), request()
    h.gateway = h.build(call_sink=SinkFailingFor(h.calls, bad))
    fired: list[bool] = []

    def another_call() -> None:
        if not fired:
            fired.append(True)
            h.gateway.complete(bad)

    h.fake.before_reply = another_call
    response = h.gateway.complete(slow)
    assert response.status == "OK" and h.archive.get(slow.request_id) is not None
    assert [(r.request_id, r.status) for r in h.calls.records] == [(slow.request_id, "OK")]
    blocked_next(h, JOURNAL)
