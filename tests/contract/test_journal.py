"""C2 : journal des transactions (DealRecord, TradeRecord)."""

from __future__ import annotations

from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from tests.factories import ARTIFACT, NOW
from traderia.core.contracts import (
    Approach,
    DataOrigin,
    DealEntry,
    DealKind,
    DealReason,
    DealRecord,
    ExecutionOrigin,
    Side,
    TradeRecord,
    TradeStatus,
    TradingMode,
)


def deal(**over: Any) -> DealRecord:
    base: dict[str, Any] = dict(
        record_id=uuid4(),
        recorded_at=NOW,
        account_ref="xm-demo-a",
        mode=TradingMode.DEMO,
        login=12345678,
        server="Demo-Server-Test",
        deal_ticket=1001,
        order_ticket=2001,
        position_ticket=3001,
        kind=DealKind.TRADE,
        kind_raw=0,
        entry=DealEntry.IN,
        reason=DealReason.EXPERT,
        reason_raw=3,
        origin=ExecutionOrigin.GATEWAY,
        command_id=uuid4(),
        magic=101,
        comment="tia:ABCDEFGHIJKL",
        symbol="XAUUSD",
        side=Side.BUY,
        volume_lots=Decimal("0.01"),
        price=Decimal("4540.00"),
        commission=Decimal("-0.05"),
        currency="USD",
        executed_at=NOW,
        time_msc=1_796_000_000_000,
        data_origin=DataOrigin.SIMULATED,
    )
    base.update(over)
    return DealRecord.model_validate(base)


def trade(**over: Any) -> TradeRecord:
    base: dict[str, Any] = dict(
        trade_id=uuid4(),
        revision=1,
        recorded_at=NOW,
        account_ref="xm-demo-a",
        mode=TradingMode.DEMO,
        mandate_id="m1-demo",
        mandate_version=1,
        approach=Approach.DETERMINISTIC,
        strategy_id="xau-orb",
        strategy_version="1.0.0",
        strategy_artifact_sha256=ARTIFACT,
        position_ticket=3001,
        open_command_id=uuid4(),
        symbol="XAUUSD",
        side=Side.BUY,
        status=TradeStatus.CLOSED,
        opened_at=NOW,
        closed_at=NOW.replace(hour=16),
        entry_volume_lots=Decimal("0.02"),
        closed_volume_lots=Decimal("0.02"),
        avg_entry_price=Decimal("4540.00"),
        avg_exit_price=Decimal("4550.00"),
        initial_stop_loss=Decimal("4530.00"),
        initial_risk_amount=Decimal("2.00"),
        gross_profit=Decimal("2.00"),
        commission=Decimal("-0.10"),
        swap=Decimal("0"),
        fee=Decimal("0"),
        net_profit=Decimal("1.90"),
        r_multiple=Decimal("0.9500"),
        close_origins=(ExecutionOrigin.GATEWAY, ExecutionOrigin.BROKER),
        deal_tickets=(1001, 1002, 1003),
        data_origin=DataOrigin.SIMULATED,
    )
    base.update(over)
    return TradeRecord.model_validate(base)


def test_trade_deal_is_complete_and_performance() -> None:
    d = deal()
    assert d.is_performance and d.net_amount == Decimal("-0.05")


def test_trade_deal_requires_symbol_side_position_volume_price() -> None:
    for field in ("symbol", "side", "position_ticket"):
        with pytest.raises(ValidationError):
            deal(**{field: None})
    with pytest.raises(ValidationError):
        deal(volume_lots=Decimal("0"))


def test_balance_operation_is_a_flow_not_performance() -> None:
    flow = deal(
        kind=DealKind.BALANCE,
        kind_raw=2,
        entry=DealEntry.NONE,
        reason=DealReason.OTHER,
        origin=ExecutionOrigin.MANUAL,
        command_id=None,
        symbol=None,
        side=None,
        position_ticket=None,
        order_ticket=None,
        volume_lots=Decimal("0"),
        price=Decimal("0"),
        profit=Decimal("50"),
        commission=Decimal("0"),
    )
    assert not flow.is_performance
    with pytest.raises(ValidationError, match="hors trading"):
        deal(kind=DealKind.BALANCE, entry=DealEntry.NONE)


def test_gateway_deal_is_linked_to_its_command_and_origin_matches_mode() -> None:
    with pytest.raises(ValidationError, match="commande"):
        deal(command_id=None)
    with pytest.raises(ValidationError, match="data_origin"):
        deal(data_origin=DataOrigin.XM_REAL)


def test_guardian_close_is_recorded_without_command() -> None:
    guardian_deal = deal(origin=ExecutionOrigin.GUARDIAN, command_id=None, entry=DealEntry.OUT)
    assert guardian_deal.origin is ExecutionOrigin.GUARDIAN


def test_closed_trade_net_and_r_multiple_are_consistent() -> None:
    t = trade()
    assert t.net_profit == Decimal("1.90") and t.r_multiple == Decimal("0.9500")
    with pytest.raises(ValidationError, match="net ="):
        trade(net_profit=Decimal("2.00"))
    with pytest.raises(ValidationError, match="r_multiple"):
        trade(r_multiple=Decimal("1"))


def test_closed_trade_must_close_all_volume_and_cite_origins() -> None:
    with pytest.raises(ValidationError, match="tout son volume"):
        trade(closed_volume_lots=Decimal("0.01"))
    with pytest.raises(ValidationError, match="origine"):
        trade(close_origins=())


def test_open_trade_has_no_close_data() -> None:
    open_trade = dict(status=TradeStatus.OPEN, closed_at=None, avg_exit_price=None, r_multiple=None)
    assert trade(**open_trade, closed_volume_lots=Decimal("0.01")).status is TradeStatus.OPEN
    with pytest.raises(ValidationError):
        trade(**{**open_trade, "r_multiple": Decimal("0.95")})


def test_initial_stop_must_be_on_the_risk_side_and_deals_unique() -> None:
    with pytest.raises(ValidationError, match="stop initial"):
        trade(initial_stop_loss=Decimal("4545"))
    with pytest.raises(ValidationError, match="deux fois"):
        trade(deal_tickets=(1001, 1001))


def test_trade_record_refuses_external_history_and_other_modes() -> None:
    """ADR 0034 (v2) : un trade simulé le dit (SIMULATED, démo seulement) ; un historique externe n'est jamais un
    trade du journal, ni une provenance réelle en démo."""
    with pytest.raises(ValidationError, match="incohérent"):
        trade(data_origin=DataOrigin.EXTERNAL_HISTORICAL)
    with pytest.raises(ValidationError, match="incohérent"):
        trade(data_origin=DataOrigin.XM_REAL)
    assert trade(data_origin=DataOrigin.SIMULATED).data_origin is DataOrigin.SIMULATED
