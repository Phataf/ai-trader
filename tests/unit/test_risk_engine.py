"""Risk Engine (jalon 1.6) : évaluation d'une intention d'entrée sur un instantané immuable, refus par défaut.

Toutes les règles sont évaluées et rapportées (pas de court-circuit) ; une pièce absente donne le refus de sa règle ;
une exception dans une règle donne un refus journalisé ; le dimensionnement ne s'applique qu'après toutes les règles.
"""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW, intent, mandate, symbol_spec
from tests.unit.test_risk_rules import event, ledger, status, tick
from traderia.control.risk import rules
from traderia.control.risk.engine import RiskContext, RiskEngine, RiskInputUnavailableError
from traderia.control.risk.rules import RiskSettings
from traderia.control.risk.sizing import RULE_BELOW_MIN_VOLUME, RULE_MARGIN_UNKNOWN
from traderia.core.contracts import (
    AssetClass,
    DataOrigin,
    KillSwitchLevel,
    KillSwitchState,
    OrderType,
    RiskDecision,
    RiskDecisionStatus,
    RiskLimits,
    StrategyHorizon,
    TradingMode,
)
from traderia.core.provenance import EnvironmentKind

# Spécification bon marché : 0,01 USD par tick de 0,01 et par lot ; stop de l'intention à 20,15 de l'ask.
SPEC = symbol_spec(asset_class=AssetClass.METAL, tick_value=Decimal("0.01"))
FINGERPRINT = "f" * 64
DECISION_ID = UUID("01890000-0000-7000-8000-000000000001")


def context(**over: Any) -> RiskContext:
    base = RiskContext(
        now=NOW,
        mandate=mandate(),
        mandate_sha256=FINGERPRINT,
        ledger=ledger(),
        spec=SPEC,
        tick=tick(),
        environment=EnvironmentKind.SIMULATION,
        kill_switch=KillSwitchState(level=KillSwitchLevel.NONE, since=NOW - timedelta(days=1)),
        integrity_allows_new_risk=True,
        integrity_checked_at=NOW - timedelta(hours=1),
        strategy_status=status(),
        registered_horizon=StrategyHorizon.INTRADAY,
        certificate_verified=False,
        spread_reference_points=Decimal("20"),
        calendar_captured_at=NOW - timedelta(hours=1),
        calendar_events=(event(),),  # dans six heures : hors fenêtre
        open_positions=0,
        last_loss_at=None,
        margin_per_lot=Decimal("100"),
        server_offset_seconds=7200,
        settings=RiskSettings(),
    )
    return dataclasses.replace(base, **over)


def engine() -> RiskEngine:
    return RiskEngine(decision_id_factory=lambda: DECISION_ID)


def _failed(decision: RiskDecision) -> set[str]:
    return {check.rule_id for check in decision.checks if not check.passed}


def test_a_compliant_intent_is_approved_and_sized() -> None:
    i = intent()
    decision = engine().evaluate(i, context())
    assert decision.status is RiskDecisionStatus.APPROVED
    assert decision.decision_id == DECISION_ID
    assert decision.intent_id == i.intent_id
    assert decision.decided_at == NOW
    assert (decision.mandate_id, decision.mandate_version) == ("m1-demo", 1)
    # 2 USD de risque, 20,15 USD par lot au stop : 0,09 lot ; marge 9 USD sur 50 permis.
    assert decision.volume_lots == Decimal("0.09")
    assert decision.risk_amount == Decimal("0.09") * Decimal("20.15")
    assert decision.margin_required == Decimal("9.00")
    assert decision.risk_amount is not None
    assert decision.risk_amount <= Decimal("2")
    assert decision.ledger_equity_before == Decimal("100")
    assert {check.rule_id for check in decision.checks} >= set(rules.ENTRY_RULE_IDS)
    assert not _failed(decision)


@pytest.mark.parametrize(
    ("over", "rule_id"),
    [
        ({"kill_switch": None}, rules.RULE_KILL_SWITCH),
        ({"kill_switch": KillSwitchState(level=KillSwitchLevel.PAUSE_ENTRIES, since=NOW)}, rules.RULE_KILL_SWITCH),
        ({"integrity_allows_new_risk": None}, rules.RULE_INTEGRITY),
        ({"strategy_status": None}, rules.RULE_STATUS),
        ({"strategy_status": status(degraded=True)}, rules.RULE_STATUS),
        ({"registered_horizon": None}, rules.RULE_HORIZON),
        ({"tick": None}, rules.RULE_PRICE),
        ({"spread_reference_points": None}, rules.RULE_SPREAD),
        ({"calendar_captured_at": None}, rules.RULE_CALENDAR),
        ({"spec": None}, rules.RULE_SYMBOL),
        ({"environment": EnvironmentKind.OPERATIONAL}, rules.RULE_PROVENANCE),
        ({"open_positions": 2}, rules.RULE_MAX_POSITIONS),
        ({"mandate": None}, rules.RULE_MANDATE_IN_FORCE),
        ({"server_offset_seconds": None, "now": NOW + timedelta(days=4)}, rules.RULE_WEEKEND),  # vendredi
    ],
)
def test_each_missing_or_blocking_piece_refuses_with_its_rule(over: dict[str, Any], rule_id: str) -> None:
    ctx = context(**over)
    i = intent(created_at=ctx.now, expires_at=ctx.now + timedelta(seconds=60))
    if ctx.tick is not None and ctx.now != NOW:
        ctx = dataclasses.replace(ctx, tick=tick(time_utc=ctx.now - timedelta(seconds=1)))
        ctx = dataclasses.replace(
            ctx, integrity_checked_at=ctx.now - timedelta(hours=1), calendar_captured_at=ctx.now - timedelta(hours=1)
        )
    decision = engine().evaluate(i, ctx)
    assert decision.status is RiskDecisionStatus.REJECTED
    assert decision.volume_lots is None
    assert rule_id in _failed(decision)


def test_every_rule_is_reported_without_short_circuit() -> None:
    ctx = context(kill_switch=None, tick=None, open_positions=5)
    decision = engine().evaluate(intent(), ctx)
    assert _failed(decision) >= {rules.RULE_KILL_SWITCH, rules.RULE_PRICE, rules.RULE_MAX_POSITIONS}
    assert {check.rule_id for check in decision.checks} >= set(rules.ENTRY_RULE_IDS)


def test_sizing_runs_only_after_every_rule_passes() -> None:
    decision = engine().evaluate(intent(), context(open_positions=5))
    assert "risk.sizing" not in {check.rule_id for check in decision.checks}


def test_an_exception_in_a_rule_is_a_logged_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(**_: object) -> None:
        raise ArithmeticError("boom")

    monkeypatch.setattr(rules, "check_spread", broken)
    with capture_logs() as logs:
        decision = engine().evaluate(intent(), context())
    assert decision.status is RiskDecisionStatus.REJECTED
    failed = [check for check in decision.checks if check.rule_id == rules.RULE_SPREAD]
    assert failed
    assert not failed[0].passed
    assert "ArithmeticError" in failed[0].detail
    assert any(entry["event"] == "risk_rule_error" and entry["rule_id"] == rules.RULE_SPREAD for entry in logs)


def test_below_the_minimum_volume_the_engine_abstains() -> None:
    decision = engine().evaluate(intent(), context(spec=symbol_spec(asset_class=AssetClass.METAL)))
    assert decision.status is RiskDecisionStatus.REJECTED
    assert _failed(decision) == {RULE_BELOW_MIN_VOLUME}


def test_unknown_margin_refuses() -> None:
    decision = engine().evaluate(intent(), context(margin_per_lot=None))
    assert _failed(decision) == {RULE_MARGIN_UNKNOWN}


def test_a_request_above_the_mandate_risk_is_reduced_never_raised() -> None:
    decision = engine().evaluate(intent(requested_risk_fraction=Decimal("0.1")), context())
    assert decision.status is RiskDecisionStatus.REDUCED
    assert decision.risk_amount is not None
    assert decision.risk_amount <= Decimal("2")


def test_a_smaller_request_is_honoured() -> None:
    decision = engine().evaluate(intent(requested_risk_fraction=Decimal("0.01")), context())
    assert decision.status is RiskDecisionStatus.APPROVED
    assert decision.volume_lots == Decimal("0.04")  # 1 USD / 20,15


def test_the_open_risk_room_caps_the_size() -> None:
    # Plafond 3 USD, 2,2 déjà engagés : 0,8 USD permis, soit 0,03 lot au lieu de 0,09.
    decision = engine().evaluate(intent(), context(ledger=ledger(open_risk=Decimal("2.2"))))
    assert decision.status is RiskDecisionStatus.REDUCED
    assert decision.volume_lots == Decimal("0.03")


def test_capital_above_the_cap_does_not_increase_the_size() -> None:
    rich = ledger(capital_start=Decimal("250"), sizing_capital=Decimal("250"), peak_performance_equity=Decimal("250"))
    assert engine().evaluate(intent(), context(ledger=rich)).volume_lots == Decimal("0.09")


def test_a_ledger_of_another_mandate_version_or_account_refuses() -> None:
    for other in (ledger(mandate_version=2), ledger(account_ref="xm-demo-b"), ledger(mandate_id="m2-demo")):
        decision = engine().evaluate(intent(), context(ledger=other))
        assert "risk.ledger.consistency" in _failed(decision)


def test_without_a_ledger_no_decision_can_be_built() -> None:
    with pytest.raises(RiskInputUnavailableError):
        engine().evaluate(intent(), context(ledger=None))


def test_without_a_mandate_the_refusal_cites_the_ledger_mandate() -> None:
    decision = engine().evaluate(intent(), context(mandate=None))
    assert decision.status is RiskDecisionStatus.REJECTED
    assert (decision.mandate_id, decision.mandate_version) == ("m1-demo", 1)


def test_real_mode_stays_locked() -> None:
    real_intent = intent(mode=TradingMode.REAL, data_origin=DataOrigin.XM_REAL)
    decision = engine().evaluate(real_intent, context())
    assert decision.status is RiskDecisionStatus.REJECTED
    assert rules.RULE_REAL_LOCKED in _failed(decision)


def test_offensive_risk_needs_a_verified_certificate() -> None:
    offensive = mandate(limits=RiskLimits(risk_per_trade=Decimal("0.05")))
    decision = engine().evaluate(intent(), context(mandate=offensive))
    assert rules.RULE_STATUS in _failed(decision)


def test_a_pending_order_is_sized_from_its_entry_price() -> None:
    limit = intent(
        order_type=OrderType.LIMIT,
        entry_price=Decimal("4540.10"),
        stop_loss=Decimal("4530.10"),
        take_profit=Decimal("4590.00"),
        pending_expires_at=NOW + timedelta(hours=1),
    )
    decision = engine().evaluate(limit, context())
    # 10 USD de stop : 10 USD par lot ; 2 USD de risque : 0,2 lot ; marge 20 USD.
    assert decision.volume_lots == Decimal("0.2")


def test_the_decision_logs_its_mandate_fingerprint_and_failed_rules() -> None:
    with capture_logs() as logs:
        decision = engine().evaluate(intent(), context(open_positions=5))
    entry = next(item for item in logs if item["event"] == "risk_decision")
    assert entry["mandate_sha256"] == FINGERPRINT
    assert entry["decision_id"] == str(decision.decision_id)
    assert entry["status"] == "REJECTED"
    assert entry["failed_rules"] == [rules.RULE_MAX_POSITIONS]


def test_the_context_is_immutable() -> None:
    ctx = context()
    with pytest.raises(dataclasses.FrozenInstanceError):
        ctx.open_positions = 3  # type: ignore[misc]


def test_decision_ids_come_from_the_injected_factory() -> None:
    ids = iter([uuid4(), uuid4()])
    eng = RiskEngine(decision_id_factory=lambda: next(ids))
    first = eng.evaluate(intent(), context())
    second = eng.evaluate(intent(), context())
    assert first.decision_id != second.decision_id
