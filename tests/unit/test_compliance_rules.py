"""Règles du Compliance Engine (jalon 1.6, incrément 2) : une fonction pure par règle, identifiant stable, refus par
défaut. Les débits sont appliqués par le limiteur du connecteur et le budget partagé (0007), pas ici : aucun
limiteur concurrent."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from tests.factories import NOW, intent, symbol_spec
from tests.unit.test_risk_rules import tick
from traderia.config.loading import read_yaml
from traderia.control.compliance import rules
from traderia.control.compliance.ports import BudgetAvailability, BudgetAvailabilityPort
from traderia.control.compliance.rules import ComplianceSettings, IntentFootprint
from traderia.core.contracts import (
    AssetClass,
    CheckResult,
    OrderType,
    PositionState,
    RateLimitPolicy,
    RequestCategory,
    RiskDecision,
    RiskDecisionStatus,
    Side,
    TradingMode,
)
from traderia.core.contracts.compliance import REQUIRED_FORBIDDEN_PRACTICES

POLICY = RateLimitPolicy.model_validate(
    read_yaml(Path(__file__).resolve().parents[2] / "config" / "compliance.yaml")["compliance"]
)
XAU = symbol_spec(asset_class=AssetClass.METAL)


def _refused(result: CheckResult, rule_id: str) -> None:
    assert result.rule_id == rule_id
    assert not result.passed
    assert result.detail


def _passed(result: CheckResult, rule_id: str) -> None:
    assert result.rule_id == rule_id
    assert result.passed, result.detail


def risk(intent_id: Any, **over: Any) -> RiskDecision:
    base: dict[str, Any] = dict(
        decision_id=uuid4(),
        intent_id=intent_id,
        decided_at=NOW,
        status=RiskDecisionStatus.APPROVED,
        mandate_id="m1-demo",
        mandate_version=1,
        volume_lots=Decimal("0.09"),
        risk_amount=Decimal("1.8135"),
        risk_fraction=Decimal("0.018135"),
        margin_required=Decimal("9"),
        ledger_equity_before=Decimal("100"),
        checks=({"rule_id": "risk.sizing", "passed": True},),
    )
    base.update(over)
    return RiskDecision.model_validate(base)


def position(**over: Any) -> PositionState:
    base: dict[str, Any] = dict(
        position_ticket=555,
        symbol="XAUUSD",
        side=Side.BUY,
        volume_lots=Decimal("0.02"),
        open_price=Decimal("4560.00"),
        stop_loss=Decimal("4540.00"),
        opened_at=NOW - timedelta(hours=1),
        magic=101,
        profit=Decimal("-2.00"),
        swap=Decimal("0"),
    )
    base.update(over)
    return PositionState.model_validate(base)


def test_rule_ids_are_stable_and_unique() -> None:
    assert len(set(rules.ENTRY_RULE_IDS)) == len(rules.ENTRY_RULE_IDS)
    assert all(rule_id.startswith("compliance.") for rule_id in rules.ENTRY_RULE_IDS)


def test_every_forbidden_practice_has_a_named_guard() -> None:
    assert set(POLICY.forbidden_practices) <= set(rules.PRACTICE_GUARDS)
    assert set(rules.PRACTICE_GUARDS) >= REQUIRED_FORBIDDEN_PRACTICES
    assert all(guard.strip() for guard in rules.PRACTICE_GUARDS.values())


# --- chaîne de décision ---------------------------------------------------------------------------------------------


def test_the_risk_decision_must_approve_this_intent() -> None:
    i = intent()
    _passed(rules.check_risk_decision(intent=i, decision=risk(i.intent_id)), rules.RULE_RISK_DECISION)
    _passed(
        rules.check_risk_decision(intent=i, decision=risk(i.intent_id, status=RiskDecisionStatus.REDUCED)),
        rules.RULE_RISK_DECISION,
    )
    _refused(rules.check_risk_decision(intent=i, decision=risk(uuid4())), rules.RULE_RISK_DECISION)
    _refused(rules.check_risk_decision(intent=i, decision=None), rules.RULE_RISK_DECISION)
    rejected = risk(
        i.intent_id,
        status=RiskDecisionStatus.REJECTED,
        volume_lots=None,
        risk_amount=None,
        risk_fraction=None,
        margin_required=None,
        checks=({"rule_id": "risk.kill_switch", "passed": False, "detail": "pause"},),
    )
    _refused(rules.check_risk_decision(intent=i, decision=rejected), rules.RULE_RISK_DECISION)


def test_intent_window() -> None:
    i = intent()
    _passed(rules.check_intent_window(intent=i, now=NOW), rules.RULE_INTENT_WINDOW)
    _refused(rules.check_intent_window(intent=i, now=i.expires_at), rules.RULE_INTENT_WINDOW)


# --- doublons -------------------------------------------------------------------------------------------------------


def test_duplicates_and_replays_are_refused() -> None:
    i = intent()
    same = IntentFootprint.of(intent(created_at=NOW - timedelta(seconds=10), expires_at=NOW + timedelta(seconds=50)))
    old = IntentFootprint.of(intent(created_at=NOW - timedelta(seconds=31), expires_at=NOW + timedelta(seconds=50)))
    other_side = IntentFootprint.of(intent(side=Side.SELL, stop_loss=Decimal("4570"), take_profit=Decimal("4500")))
    replay = IntentFootprint.of(i)

    def check(recent: tuple[IntentFootprint, ...] | None) -> CheckResult:
        return rules.check_duplicate(intent=i, recent=recent, now=NOW, policy=POLICY)

    _passed(check(()), rules.RULE_DUPLICATE)
    _passed(check((old, other_side)), rules.RULE_DUPLICATE)
    _refused(check((same,)), rules.RULE_DUPLICATE)
    _refused(check((replay,)), rules.RULE_DUPLICATE)
    _refused(check(None), rules.RULE_DUPLICATE)  # historique indisponible


# --- pratiques interdites -------------------------------------------------------------------------------------------


def test_adding_to_a_losing_position_is_refused() -> None:
    i = intent()

    def check(positions: tuple[PositionState, ...] | None) -> CheckResult:
        return rules.check_averaging_down(intent=i, positions=positions)

    _passed(check(()), rules.RULE_AVERAGING_DOWN)
    _refused(check((position(),)), rules.RULE_AVERAGING_DOWN)  # même symbole, même côté, en perte
    _refused(check((position(profit=Decimal("1"), swap=Decimal("-1.5")),)), rules.RULE_AVERAGING_DOWN)
    _passed(check((position(profit=Decimal("3")),)), rules.RULE_AVERAGING_DOWN)
    _passed(check((position(side=Side.SELL),)), rules.RULE_AVERAGING_DOWN)
    _passed(check((position(symbol="EURUSD"),)), rules.RULE_AVERAGING_DOWN)
    _refused(check(None), rules.RULE_AVERAGING_DOWN)


def test_opposite_positions_across_accounts_warn_in_demo_and_refuse_in_real() -> None:
    i = intent()
    opposite = {"xm-demo-b": (position(side=Side.SELL),)}

    def check(others: Mapping[str, tuple[PositionState, ...]] | None, mode: TradingMode) -> CheckResult:
        return rules.check_inter_account_opposite(intent=i, other_accounts=others, mode=mode, policy=POLICY)

    clean = check({"xm-demo-b": (position(),)}, TradingMode.DEMO)
    _passed(clean, rules.RULE_INTER_ACCOUNT)
    assert not clean.detail
    warned = check(opposite, TradingMode.DEMO)
    _passed(warned, rules.RULE_INTER_ACCOUNT)
    assert "avertissement" in warned.detail
    _refused(check(opposite, TradingMode.REAL), rules.RULE_INTER_ACCOUNT)
    _refused(check(None, TradingMode.REAL), rules.RULE_INTER_ACCOUNT)
    unknown_demo = check(None, TradingMode.DEMO)
    _passed(unknown_demo, rules.RULE_INTER_ACCOUNT)
    assert "avertissement" in unknown_demo.detail


# --- contraintes de l'instrument ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("trade_mode", "side", "passed"),
    [
        (4, Side.BUY, True),
        (4, Side.SELL, True),
        (1, Side.BUY, True),
        (1, Side.SELL, False),
        (2, Side.SELL, True),
        (2, Side.BUY, False),
        (3, Side.BUY, False),
        (0, Side.BUY, False),
        (9, Side.BUY, False),
    ],
)
def test_trade_mode(trade_mode: int, side: Side, passed: bool) -> None:
    result = rules.check_trade_mode(spec=symbol_spec(trade_mode=trade_mode), side=side)
    assert result.rule_id == rules.RULE_TRADE_MODE
    assert result.passed is passed


def test_market_stops_respect_the_stops_level() -> None:
    i = intent()  # achat, stop 4530,10, objectif 4590 ; bid 4550,00, ask 4550,25

    def check(level: int) -> CheckResult:
        return rules.check_stops_level(intent=i, spec=symbol_spec(stops_level_points=level), tick=tick())

    _passed(check(1990), rules.RULE_STOPS_LEVEL)  # 19,90 de distance au bid
    _refused(check(1991), rules.RULE_STOPS_LEVEL)
    _refused(rules.check_stops_level(intent=i, spec=XAU, tick=None), rules.RULE_STOPS_LEVEL)


def test_a_zero_stops_level_falls_back_to_the_current_spread() -> None:
    assert rules.STOPS_LEVEL_ZERO_HYPOTHESIS == "H-XM-LIM-STOPS-ZERO"
    tight = intent(stop_loss=Decimal("4549.80"), take_profit=Decimal("4590.00"))  # 0,20 < spread 0,25
    _refused(rules.check_stops_level(intent=tight, spec=XAU, tick=tick()), rules.RULE_STOPS_LEVEL)
    _passed(rules.check_stops_level(intent=intent(), spec=XAU, tick=tick()), rules.RULE_STOPS_LEVEL)


def test_the_take_profit_respects_the_stops_level_too() -> None:
    near_target = intent(take_profit=Decimal("4550.10"))
    _refused(rules.check_stops_level(intent=near_target, spec=XAU, tick=tick()), rules.RULE_STOPS_LEVEL)


def _pending(order_type: OrderType, side: Side, entry: str, stop: str, target: str) -> Any:
    return intent(
        order_type=order_type,
        side=side,
        entry_price=Decimal(entry),
        stop_loss=Decimal(stop),
        take_profit=Decimal(target),
        pending_expires_at=NOW + timedelta(hours=1),
    )


@pytest.mark.parametrize(
    ("order_type", "side", "levels", "passed"),
    [
        (OrderType.LIMIT, Side.BUY, ("4540.10", "4530.10", "4590"), True),  # sous l'ask
        (OrderType.LIMIT, Side.BUY, ("4560.00", "4550.00", "4590"), False),  # au-dessus de l'ask : mauvais côté
        (OrderType.STOP, Side.BUY, ("4560.00", "4550.00", "4590"), True),
        (OrderType.STOP, Side.BUY, ("4540.00", "4530.00", "4590"), False),
        (OrderType.LIMIT, Side.SELL, ("4560.00", "4570.00", "4500"), True),  # au-dessus du bid
        (OrderType.STOP, Side.SELL, ("4540.00", "4550.00", "4500"), True),
        (OrderType.STOP, Side.SELL, ("4549.90", "4560.00", "4500"), False),  # 0,10 du bid < 0,25 de spread
    ],
)
def test_pending_orders_sit_on_the_right_side_beyond_the_stops_level(
    order_type: OrderType, side: Side, levels: tuple[str, str, str], passed: bool
) -> None:
    entry, stop, target = levels
    result = rules.check_stops_level(intent=_pending(order_type, side, entry, stop, target), spec=XAU, tick=tick())
    assert result.rule_id == rules.RULE_STOPS_LEVEL
    assert result.passed is passed


def test_filling_mode_must_be_available_for_market_orders() -> None:
    _passed(rules.check_filling(intent=intent(), spec=XAU), rules.RULE_FILLING)
    _passed(
        rules.check_filling(intent=intent(), spec=symbol_spec(filling_modes=("IOC",), filling_flags_raw=2)),
        rules.RULE_FILLING,
    )
    _refused(
        rules.check_filling(intent=intent(), spec=symbol_spec(filling_modes=(), filling_flags_raw=0)),
        rules.RULE_FILLING,
    )
    pending = _pending(OrderType.LIMIT, Side.BUY, "4540.10", "4530.10", "4590")
    no_flags = symbol_spec(filling_modes=(), filling_flags_raw=0)
    result = rules.check_filling(intent=pending, spec=no_flags)
    _passed(result, rules.RULE_FILLING)
    assert "H-SYM-02" in result.detail


@pytest.mark.parametrize(
    ("volume", "passed"),
    [("0.09", True), ("0.01", True), ("50", True), ("0.005", False), ("0.015", False), ("50.01", False)],
)
def test_the_approved_volume_fits_the_instrument(volume: str, passed: bool) -> None:
    result = rules.check_volume(volume_lots=Decimal(volume), spec=XAU)
    assert result.rule_id == rules.RULE_VOLUME
    assert result.passed is passed


# --- débits : port de lecture seule du budget partagé ---------------------------------------------------------------


class FakeBudget:
    """Port de lecture du budget partagé : aucune réservation, capacité restante par clé."""

    def __init__(self, availability: BudgetAvailability | None) -> None:
        self._availability = availability
        self.calls: list[tuple[str, RequestCategory]] = []

    def availability(self, account_ref: str, category: RequestCategory, at_utc: datetime) -> BudgetAvailability | None:
        self.calls.append((account_ref, category))
        return self._availability


SETTINGS = ComplianceSettings()


def test_settings_defaults_and_bounds() -> None:
    assert SETTINGS.unknown_budget_retry_seconds == 5
    assert not hasattr(SETTINGS, "same_account_hedging_refused")  # ADR 0040 : aucun réglage ne désactive le refus
    for bad in (0, 61):
        with pytest.raises(ValueError, match="hors bornes"):
            ComplianceSettings(unknown_budget_retry_seconds=bad)


def test_the_port_is_read_only() -> None:
    assert not hasattr(BudgetAvailabilityPort, "reserve")
    assert isinstance(FakeBudget(None), BudgetAvailabilityPort)


def test_capacity_left_on_every_key_passes() -> None:
    budget = BudgetAvailability(remaining={"system:TRADE": 40, "account:xm-demo-a:TRADE": 3}, next_free_at=None)
    result, not_before = rules.check_rate(availability=budget, now=NOW, settings=SETTINGS)
    _passed(result, rules.RULE_RATE)
    assert not_before is None


def test_an_exhausted_key_delays_until_it_frees() -> None:
    freed = NOW + timedelta(seconds=12)
    budget = BudgetAvailability(remaining={"system:TRADE": 40, "account:xm-demo-a:TRADE": 0}, next_free_at=freed)
    result, not_before = rules.check_rate(availability=budget, now=NOW, settings=SETTINGS)
    _refused(result, rules.RULE_RATE)
    assert not_before == freed


def test_an_exhausted_key_without_a_free_time_delays_by_the_retry_setting() -> None:
    budget = BudgetAvailability(remaining={"account:xm-demo-a:TRADE": 0}, next_free_at=None)
    _, not_before = rules.check_rate(availability=budget, now=NOW, settings=SETTINGS)
    assert not_before == NOW + timedelta(seconds=5)


@pytest.mark.parametrize("availability", [None, BudgetAvailability(remaining={}, next_free_at=None)])
def test_unknown_availability_delays_never_passes(availability: BudgetAvailability | None) -> None:
    result, not_before = rules.check_rate(availability=availability, now=NOW, settings=SETTINGS)
    _refused(result, rules.RULE_RATE)
    assert "budget indisponible" in result.detail
    assert not_before == NOW + timedelta(seconds=SETTINGS.unknown_budget_retry_seconds)


def test_rate_is_the_only_delaying_rule() -> None:
    assert frozenset({rules.RULE_RATE}) == rules.DELAYING_RULE_IDS


# --- couverture dans un même compte (ADR 0040, option A) ------------------------------------------------------------


def test_no_setting_can_switch_off_the_same_account_hedging_refusal() -> None:
    with pytest.raises(TypeError):
        ComplianceSettings(same_account_hedging_refused=False)  # type: ignore[call-arg]


def test_same_account_opposite_positions_are_always_refused() -> None:
    i = intent()

    def check(positions: tuple[PositionState, ...] | None, settings: ComplianceSettings = SETTINGS) -> CheckResult:
        return rules.check_same_account_hedging(
            intent=i, positions=positions, resting_orders=(), unsettled_entries=(), settings=settings
        )

    _passed(check(()), rules.RULE_SAME_ACCOUNT_HEDGING)
    _passed(check((position(),)), rules.RULE_SAME_ACCOUNT_HEDGING)  # même côté : autre règle
    _passed(check((position(side=Side.SELL, symbol="EURUSD"),)), rules.RULE_SAME_ACCOUNT_HEDGING)
    opposite = (position(side=Side.SELL, profit=Decimal("4")),)
    _refused(check(opposite), rules.RULE_SAME_ACCOUNT_HEDGING)
    _refused(check(None), rules.RULE_SAME_ACCOUNT_HEDGING)
    assert "provisoire" not in check(opposite).detail
    assert rules.RULE_SAME_ACCOUNT_HEDGING in rules.ENTRY_RULE_IDS
    assert rules.RULE_RATE in rules.ENTRY_RULE_IDS
