"""Cycles financiers et notions temporelles indépendantes (ADR 0020)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from pydantic import ValidationError

from traderia.core.contracts import (
    DEFAULT_EVALUATION_WINDOWS,
    Approach,
    CycleKind,
    CyclePolicy,
    EvaluationWindows,
    FinancialCycle,
    HoldingRules,
    LossBudget,
    Mandate,
    MandateLedgerState,
    ProfitOption,
    ProfitTargets,
    RiskLimits,
    SizingRules,
    StrategyHorizon,
    StrategyRef,
    TargetEvent,
    TradingMode,
    ValidationStatus,
)
from traderia.core.contracts.enums import AssetClass

NOW = datetime(2026, 12, 7, 14, 35, tzinfo=UTC)


def mandate(**over: object) -> Mandate:
    base: dict[str, object] = dict(
        mandate_id="m1-demo",
        version=1,
        mode=TradingMode.DEMO,
        account_refs=("xm-demo-a",),
        valid_from=NOW,
        limits=RiskLimits(risk_per_trade=Decimal("0.02")),
        allowed_asset_classes=(AssetClass.METAL,),
        allowed_approaches=(Approach.DETERMINISTIC,),
        signed_by="owner-2026",
    )
    base.update(over)
    return Mandate.model_validate(base)


def test_every_cycle_kind_is_accepted() -> None:
    assert FinancialCycle(kind=CycleKind.WEEKLY).length_days is None
    assert FinancialCycle(kind=CycleKind.MONTHLY).kind is CycleKind.MONTHLY
    assert FinancialCycle(kind=CycleKind.CUSTOM, length_days=91).length_days == 91
    assert FinancialCycle().kind is CycleKind.CONTINUOUS


def test_custom_cycle_requires_length_and_other_kinds_refuse_it() -> None:
    with pytest.raises(ValidationError, match="CUSTOM"):
        FinancialCycle(kind=CycleKind.CUSTOM)
    with pytest.raises(ValidationError, match="CUSTOM"):
        FinancialCycle(kind=CycleKind.MONTHLY, length_days=30)


def test_cycle_can_end_on_gain_or_loss_limit() -> None:
    c = FinancialCycle(kind=CycleKind.MONTHLY, end_on_gain_pct=Decimal("100"), end_on_loss_pct=Decimal("50"))
    assert c.end_on_gain_pct == 100 and c.end_on_loss_pct == 50
    with pytest.raises(ValidationError):
        FinancialCycle(end_on_loss_pct=Decimal("120"))


def test_continuous_operation_never_resets_capital() -> None:
    with pytest.raises(ValidationError, match="continu"):
        FinancialCycle(kind=CycleKind.CONTINUOUS, virtual_reset_in_demo=True)


def test_securing_needs_a_fraction() -> None:
    with pytest.raises(ValidationError, match="secure_fraction"):
        FinancialCycle(capital_policy=CyclePolicy.SECURING)


def test_targets_are_sorted_and_never_trigger_an_automatic_withdrawal() -> None:
    assert ProfitTargets().thresholds_pct == (Decimal("25"), Decimal("50"), Decimal("100"), Decimal("200"))
    with pytest.raises(ValidationError, match="croissants"):
        ProfitTargets(thresholds_pct=(Decimal("100"), Decimal("50")))
    with pytest.raises(ValidationError, match="retrait"):
        ProfitTargets(on_target=ProfitOption.PROPOSE_WITHDRAWAL)


def test_target_event_proposes_but_never_applies_a_withdrawal() -> None:
    base = dict(
        event_id=uuid4(),
        at=NOW,
        mandate_id="m1-demo",
        account_ref="xm-demo-a",
        cycle_id="2027-01",
        threshold_pct=Decimal("100"),
        capital_value=Decimal("201"),
        capital_reference=Decimal("100"),
        options=tuple(ProfitOption),
        rationale="objectif atteint",
    )
    assert TargetEvent.model_validate({**base, "applied_action": ProfitOption.CONTINUE}).options
    with pytest.raises(ValidationError, match="retrait"):
        TargetEvent.model_validate({**base, "applied_action": ProfitOption.PROPOSE_WITHDRAWAL})


def test_sizing_defaults_to_capped_capital_and_cap_is_bounded() -> None:
    assert SizingRules().base.value == "CAPPED_CAPITAL"
    with pytest.raises(ValidationError):
        SizingRules(cap_multiple=Decimal("0.5"))
    with pytest.raises(ValidationError):
        SizingRules(cap_multiple=Decimal("11"))


def test_real_mandate_requires_total_loss_budget() -> None:
    real = dict(mode=TradingMode.REAL, account_refs=("xm-real-1",))
    with pytest.raises(ValidationError, match="budget total de perte"):
        mandate(**real)
    assert mandate(**real, loss_budget=LossBudget(total_usd=Decimal("300"))).mode is TradingMode.REAL


def test_real_mandate_refuses_automatic_capital_reset() -> None:
    with pytest.raises(ValidationError, match="remise à niveau"):
        mandate(
            mode=TradingMode.REAL,
            account_refs=("xm-real-1",),
            loss_budget=LossBudget(total_usd=Decimal("300")),
            cycle=FinancialCycle(kind=CycleKind.MONTHLY, virtual_reset_in_demo=True),
        )


def test_loss_budget_per_cycle_cannot_exceed_total() -> None:
    with pytest.raises(ValidationError):
        LossBudget(total_usd=Decimal("100"), per_cycle_usd=Decimal("150"))


def test_evaluation_window_floors_cannot_be_lowered() -> None:
    with pytest.raises(ValidationError):
        EvaluationWindows(statistical_gate_min_trades=120)
    with pytest.raises(ValidationError):
        EvaluationWindows(technical_gate_trading_days=10)
    with pytest.raises(ValidationError):
        EvaluationWindows(mandate_increase_delay_hours=1)


@pytest.mark.parametrize("kind", list(CycleKind))
def test_evaluation_windows_do_not_depend_on_the_financial_cycle(kind: CycleKind) -> None:
    cycle = FinancialCycle(kind=kind, length_days=28 if kind is CycleKind.CUSTOM else None)
    m = mandate(cycle=cycle)
    assert m.cycle.kind is kind
    assert EvaluationWindows() == DEFAULT_EVALUATION_WINDOWS
    assert DEFAULT_EVALUATION_WINDOWS.technical_gate_trading_days == 20
    assert DEFAULT_EVALUATION_WINDOWS.source_evaluation_trading_days == 40
    assert DEFAULT_EVALUATION_WINDOWS.statistical_gate_min_trades == 150
    # aucune fenêtre ne s'exprime en cycles, aucun cycle ne porte de fenêtre d'évaluation
    assert not any("cycle" in name for name in EvaluationWindows.model_fields)
    assert not set(EvaluationWindows.model_fields) & set(FinancialCycle.model_fields)


def test_cycle_end_never_closes_positions() -> None:
    fields = set(FinancialCycle.model_fields) | set(HoldingRules.model_fields)
    assert not any("close" in name or "flatten" in name for name in fields)
    assert HoldingRules().allowed_horizons == tuple(StrategyHorizon)


def test_strategy_horizon_defaults_to_intraday() -> None:
    ref = StrategyRef(
        approach=Approach.DETERMINISTIC,
        strategy_id="xau-orb",
        strategy_version="1.0.0",
        validation_status=ValidationStatus.DEMO_ADMITTED,
    )
    assert ref.horizon is StrategyHorizon.INTRADAY


def test_ledger_sizing_capital_cannot_exceed_trading_capital() -> None:
    base = dict(
        account_ref="xm-demo-a",
        mandate_id="m1-demo",
        cycle_id="continu",
        cycle_kind=CycleKind.CONTINUOUS,
        cycle_started_at=NOW - timedelta(days=30),
        as_of=NOW,
        capital_start=Decimal("100"),
        realized_pnl=Decimal("150"),
        unrealized_pnl=Decimal("0"),
        reserve=Decimal("50"),
        margin_used=Decimal("0"),
        open_risk=Decimal("0"),
        trades_today=0,
        consecutive_losses=0,
    )
    ok = MandateLedgerState.model_validate({**base, "sizing_capital": Decimal("100")})
    assert ok.trading_capital == Decimal("200") and ok.equity == Decimal("250")
    with pytest.raises(ValidationError, match="dimensionnement"):
        MandateLedgerState.model_validate({**base, "sizing_capital": Decimal("210")})
