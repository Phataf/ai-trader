"""Fabriques de contrats pour les tests : valeurs fictives, jamais un compte ni un secret réels.

Les objets fictifs portent la provenance ``SIMULATED`` (ADR 0034 §5) ; seul le certificat de qualification, réservé
par contrat aux preuves XM, garde ``XM_DEMO`` (fichier de la liste fermée de ``tests/unit/test_xm_label_guard.py``)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

from traderia.core.contracts import (
    AccountSnapshot,
    Approach,
    AssetClass,
    DataOrigin,
    FinancialCycle,
    ManagementAction,
    ManagementCommand,
    ManagementReason,
    Mandate,
    OrderCommand,
    OrderType,
    QualificationCertificate,
    RiskLimits,
    Side,
    SizingBase,
    StrategyHorizon,
    StrategyRef,
    SymbolSpec,
    TradeIntent,
    TradingMode,
    ValidationStatus,
)
from traderia.core.ids import order_comment, uuid7

NOW = datetime(2026, 12, 7, 14, 35, tzinfo=UTC)
ARTIFACT = "a1" * 32
CONFIG = "c2" * 32
HMAC_KEY_ID = "order-hmac-2026-12"
HMAC_KEY = b"k" * 32


def strategy(approach: Approach = Approach.DETERMINISTIC, **over: Any) -> StrategyRef:
    base: dict[str, Any] = dict(
        approach=approach,
        strategy_id="xau-orb",
        strategy_version="1.0.0",
        artifact_sha256=ARTIFACT,
        config_sha256=CONFIG,
        declared_status=ValidationStatus.DEMO_ADMITTED,
    )
    base.update(over)
    return StrategyRef.model_validate(base)


def intent(**over: Any) -> TradeIntent:
    base: dict[str, Any] = dict(
        intent_id=uuid7(),
        created_at=NOW,
        expires_at=NOW + timedelta(seconds=60),
        account_ref="xm-demo-a",
        mode=TradingMode.DEMO,
        symbol="XAUUSD",
        side=Side.BUY,
        order_type=OrderType.MARKET,
        stop_loss=Decimal("4530.10"),
        take_profit=Decimal("4590.00"),
        source=strategy(),
        rationale="cassure haussière du premier chandelier",
        data_origin=DataOrigin.SIMULATED,
    )
    base.update(over)
    return TradeIntent.model_validate(base)


def command(**over: Any) -> OrderCommand:
    cid = uuid7()
    base: dict[str, Any] = dict(
        command_id=cid,
        intent_id=uuid4(),
        risk_decision_id=uuid4(),
        compliance_decision_id=uuid4(),
        created_at=NOW,
        expires_at=NOW + timedelta(seconds=30),
        account_ref="xm-demo-a",
        mode=TradingMode.DEMO,
        expected_login=12345678,
        expected_server="Demo-Server-Test",
        symbol="XAUUSD",
        side=Side.BUY,
        order_type=OrderType.MARKET,
        volume_lots=Decimal("0.01"),
        stop_loss=Decimal("4530.10"),
        max_deviation_points=30,
        magic=101,
        comment=order_comment(cid),
        key_id=HMAC_KEY_ID,
    )
    base.update(over)
    return OrderCommand.model_validate(base)


def management(**over: Any) -> ManagementCommand:
    cid = uuid7()
    base: dict[str, Any] = dict(
        command_id=cid,
        reason=ManagementReason.INTENT,
        management_intent_id=uuid4(),
        risk_decision_id=uuid4(),
        compliance_decision_id=uuid4(),
        created_at=NOW,
        expires_at=NOW + timedelta(seconds=30),
        account_ref="xm-demo-a",
        mode=TradingMode.DEMO,
        expected_login=12345678,
        expected_server="Demo-Server-Test",
        action=ManagementAction.MOVE_STOP,
        symbol="XAUUSD",
        position_ticket=555,
        position_side=Side.BUY,
        position_volume_lots=Decimal("0.02"),
        current_stop_loss=Decimal("4530.10"),
        new_stop_loss=Decimal("4540.00"),
        magic=101,
        comment=order_comment(cid),
        key_id=HMAC_KEY_ID,
    )
    base.update(over)
    return ManagementCommand.model_validate(base)


def mandate(**over: Any) -> Mandate:
    base: dict[str, Any] = dict(
        mandate_id="m1-demo",
        version=1,
        issued_at=NOW - timedelta(days=1),
        mode=TradingMode.DEMO,
        account_refs=("xm-demo-a",),
        valid_from=NOW,
        valid_until=NOW + timedelta(days=90),
        limits=RiskLimits(risk_per_trade=Decimal("0.02")),
        cycle=FinancialCycle(),
        allowed_asset_classes=(AssetClass.METAL,),
        allowed_approaches=(Approach.DETERMINISTIC,),
    )
    base.update(over)
    return Mandate.model_validate(base)


def certificate(**over: Any) -> QualificationCertificate:
    base: dict[str, Any] = dict(
        certificate_id=uuid4(),
        issued_at=NOW,
        expires_at=NOW + timedelta(days=30),
        gate_rules_version="1.0.0",
        strategy_id="xau-orb",
        strategy_version="1.0.0",
        strategy_artifact_sha256=ARTIFACT,
        strategy_config_sha256=CONFIG,
        approach=Approach.DETERMINISTIC,
        symbols=("XAUUSD",),
        horizons=(StrategyHorizon.INTRADAY,),
        account_refs=("xm-demo-a",),
        max_risk_per_trade=Decimal("0.10"),
        sizing_base=SizingBase.CAPPED_CAPITAL,
        max_cap_multiple=Decimal("1"),
        cost_model_version="1.0.0",
        cost_model_sha256="d3" * 32,
        mean_cost_r=Decimal("0.08"),
        data_origins=(DataOrigin.XM_DEMO,),
        window_start=NOW - timedelta(days=90),
        window_end=NOW,
        n_trades=180,
        mean_net_r=Decimal("0.25"),
        sd_net_r=Decimal("1.2"),
        edge_lower_bound_r=Decimal("0.10"),
        p_value_one_sided=Decimal("0.004"),
        family_size=3,
        p_value_holm=Decimal("0.012"),
        alpha=Decimal("0.05"),
        random_control_mean_net_r=Decimal("-0.05"),
        decision="PASSED",
        evidence_sha256="e4" * 32,
    )
    base.update(over)
    return QualificationCertificate.model_validate(base)


def account(**over: Any) -> AccountSnapshot:
    base: dict[str, Any] = dict(
        snapshot_id=uuid4(),
        captured_at=NOW,
        server_time=NOW,
        account_ref="xm-demo-a",
        mode=TradingMode.DEMO,
        trade_mode_raw=0,
        trade_mode_reported="DEMO",
        margin_mode_raw=2,
        margin_mode="RETAIL_HEDGING",
        login=12345678,
        server="Demo-Server-Test",
        currency="USD",
        leverage=1000,
        balance=Decimal("100000"),
        equity=Decimal("100000"),
        margin=Decimal("0"),
        free_margin=Decimal("100000"),
        trade_allowed=True,
        trade_expert=True,
        terminal_trade_allowed=True,
        terminal_connected=True,
        data_origin=DataOrigin.SIMULATED,
    )
    base.update(over)
    return AccountSnapshot.model_validate(base)


def symbol_spec(**over: Any) -> SymbolSpec:
    base: dict[str, Any] = dict(
        account_ref="xm-demo-a",
        server="Demo-Server-Test",
        captured_at=NOW,
        symbol="XAUUSD",
        currency_base="XAU",
        currency_profit="USD",
        currency_margin="USD",
        digits=2,
        point=Decimal("0.01"),
        contract_size=Decimal("100"),
        tick_size=Decimal("0.01"),
        tick_value=Decimal("1"),
        volume_min=Decimal("0.01"),
        volume_max=Decimal("50"),
        volume_step=Decimal("0.01"),
        stops_level_points=0,
        freeze_level_points=0,
        trade_mode=4,
        execution_mode_raw=2,
        execution_mode="MARKET",
        filling_flags_raw=3,
        filling_modes=("FOK", "IOC"),
        expiration_flags_raw=15,
        expiration_modes=("GTC", "DAY", "SPECIFIED", "SPECIFIED_DAY"),
        order_flags_raw=127,
        calc_mode_raw=2,
        calc_mode="CFD",
        spread_points_current=25,
        spread_floating=True,
        margin_initial=Decimal("0"),
        margin_maintenance=Decimal("0"),
        swap_long=Decimal("-50.5"),
        swap_short=Decimal("20.1"),
        swap_mode=1,
        swap_rollover3days_raw=3,
        swap_triple_day="WEDNESDAY",
        visible=True,
        data_origin=DataOrigin.SIMULATED,
    )
    base.update(over)
    return SymbolSpec.model_validate(base)
