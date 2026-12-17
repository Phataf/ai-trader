"""Compliance Engine (jalon 1.6, incrément 2) : toutes les règles évaluées et rapportées, refus par défaut ; seul le
budget de requêtes diffère (DELAYED) ; un refus l'emporte toujours sur un report."""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW, intent
from tests.unit.test_compliance_rules import POLICY, XAU, FakeBudget, position, risk
from tests.unit.test_risk_rules import tick
from traderia.control.compliance import rules
from traderia.control.compliance.engine import ComplianceContext, ComplianceEngine
from traderia.control.compliance.ports import BudgetAvailability
from traderia.core.contracts import (
    ComplianceDecision,
    ComplianceStatus,
    RequestCategory,
    Side,
    TradeIntent,
)

DECISION_ID = UUID("01890000-0000-7000-8000-000000000002")
FULL = BudgetAvailability(remaining={"system:TRADE": 60, "account:xm-demo-a:TRADE": 19}, next_free_at=None)


def context(i: TradeIntent, **over: Any) -> ComplianceContext:
    base = ComplianceContext(
        now=NOW,
        policy=POLICY,
        risk_decision=risk(i.intent_id),
        spec=XAU,
        tick=tick(),
        recent_intents=(),
        positions=(),
        resting_orders=(),
        unsettled_entries=(),
        other_accounts={},
    )
    return dataclasses.replace(base, **over)


def engine(budget: Any = None) -> ComplianceEngine:
    return ComplianceEngine(budget=budget or FakeBudget(FULL), decision_id_factory=lambda: DECISION_ID)


def _failed(decision: ComplianceDecision) -> set[str]:
    return {check.rule_id for check in decision.checks if not check.passed}


def test_a_compliant_intent_is_allowed_and_reads_the_trade_budget() -> None:
    i = intent()
    budget = FakeBudget(FULL)
    decision = engine(budget).evaluate(i, context(i))
    assert decision.status is ComplianceStatus.ALLOWED
    assert decision.decision_id == DECISION_ID
    assert decision.intent_id == i.intent_id
    assert decision.decided_at == NOW
    assert decision.not_before is None
    assert {check.rule_id for check in decision.checks} == set(rules.ENTRY_RULE_IDS)
    assert budget.calls == [("xm-demo-a", RequestCategory.TRADE)]


def test_an_exhausted_budget_delays_the_intent() -> None:
    i = intent()
    freed = NOW + timedelta(seconds=20)
    budget = FakeBudget(BudgetAvailability(remaining={"account:xm-demo-a:TRADE": 0}, next_free_at=freed))
    decision = engine(budget).evaluate(i, context(i))
    assert decision.status is ComplianceStatus.DELAYED
    assert decision.not_before == freed
    assert _failed(decision) == {rules.RULE_RATE}


@pytest.mark.parametrize("availability", [None, BudgetAvailability(remaining={}, next_free_at=None)])
def test_an_unknown_budget_delays_never_allows(availability: BudgetAvailability | None) -> None:
    i = intent()
    decision = engine(FakeBudget(availability)).evaluate(i, context(i))
    assert decision.status is ComplianceStatus.DELAYED
    assert decision.not_before == NOW + timedelta(seconds=5)


def test_a_failing_budget_port_delays_and_is_logged() -> None:
    class BrokenBudget:
        def availability(self, account_ref: str, category: RequestCategory, at_utc: datetime) -> BudgetAvailability:
            raise ConnectionError("pg down")

    i = intent()
    with capture_logs() as logs:
        decision = engine(BrokenBudget()).evaluate(i, context(i))
    assert decision.status is ComplianceStatus.DELAYED
    assert any(entry["event"] == "compliance_budget_error" for entry in logs)


def test_a_refusal_wins_over_a_delay() -> None:
    i = intent()
    budget = FakeBudget(None)
    decision = engine(budget).evaluate(i, context(i, positions=(position(),)))  # moyenne à la baisse
    assert decision.status is ComplianceStatus.REJECTED
    assert _failed(decision) >= {rules.RULE_AVERAGING_DOWN, rules.RULE_RATE}
    assert decision.not_before is None


@pytest.mark.parametrize(
    ("over", "rule_id"),
    [
        ({"risk_decision": None}, rules.RULE_RISK_DECISION),
        ({"recent_intents": None}, rules.RULE_DUPLICATE),
        ({"positions": None}, rules.RULE_AVERAGING_DOWN),
        ({"positions": (position(side=Side.SELL, profit=Decimal("3")),)}, rules.RULE_SAME_ACCOUNT_HEDGING),
        ({"spec": None}, rules.RULE_TRADE_MODE),
        ({"spec": None}, rules.RULE_STOPS_LEVEL),
        ({"spec": None}, rules.RULE_VOLUME),
        ({"tick": None}, rules.RULE_STOPS_LEVEL),
        ({"now": NOW + timedelta(minutes=2)}, rules.RULE_INTENT_WINDOW),
    ],
)
def test_each_missing_or_blocking_piece_refuses_with_its_rule(over: dict[str, Any], rule_id: str) -> None:
    i = intent()
    decision = engine().evaluate(i, context(i, **over))
    assert decision.status is ComplianceStatus.REJECTED
    assert rule_id in _failed(decision)


def test_every_rule_is_reported_without_short_circuit() -> None:
    i = intent()
    decision = engine(FakeBudget(None)).evaluate(i, context(i, spec=None, recent_intents=None))
    assert {check.rule_id for check in decision.checks} == set(rules.ENTRY_RULE_IDS)


def test_an_exception_in_a_rule_is_a_logged_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(**_: object) -> None:
        raise ArithmeticError("boom")

    monkeypatch.setattr(rules, "check_stops_level", broken)
    i = intent()
    with capture_logs() as logs:
        decision = engine().evaluate(i, context(i))
    assert decision.status is ComplianceStatus.REJECTED
    failed = next(check for check in decision.checks if check.rule_id == rules.RULE_STOPS_LEVEL)
    assert "ArithmeticError" in failed.detail
    assert any(entry["event"] == "compliance_rule_error" for entry in logs)


def test_demo_warnings_are_allowed_and_logged() -> None:
    i = intent()
    others = {"xm-demo-b": (position(side=Side.SELL),)}
    with capture_logs() as logs:
        decision = engine().evaluate(i, context(i, other_accounts=others))
    assert decision.status is ComplianceStatus.ALLOWED
    entry = next(item for item in logs if item["event"] == "compliance_decision")
    assert entry["status"] == "ALLOWED"
    assert entry["warnings"] == [rules.RULE_INTER_ACCOUNT]
    assert entry["decision_id"] == str(DECISION_ID)


def test_the_volume_checked_is_the_risk_decision_volume() -> None:
    i = intent()
    odd = risk(i.intent_id, volume_lots=Decimal("0.015"))
    decision = engine().evaluate(i, context(i, risk_decision=odd))
    assert _failed(decision) == {rules.RULE_VOLUME}


def test_the_context_is_immutable() -> None:
    i = intent()
    ctx = context(i)
    with pytest.raises(dataclasses.FrozenInstanceError):
        ctx.positions = ()  # type: ignore[misc]
