"""Outillage des tests du faux terminal : symboles et compte fictifs (aucun nom ni aucune valeur XM), horloge figée.

Le serveur fictif est à UTC+2 ; ``START`` tombe un lundi à 08:00 UTC, soit 10:00 à l'heure du serveur.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from traderia.core.ports import (
    BrokerOrderType,
    BrokerRequest,
    BrokerSymbolInfo,
    FillingPolicy,
    FixedClock,
    SecretValue,
    TradeAction,
)
from traderia.mt5.fake_broker import FakeAccount, FakeBroker, FakeSession, FakeSymbol

START = datetime(2027, 1, 4, 8, 0, tzinfo=UTC)
OFFSET_SECONDS = 7200
START_SERVER_S = int(START.timestamp()) + OFFSET_SECONDS
FX = "TESTFX"
GOLD = "TESTGOLD"
LOGIN = 99000001
SERVER = "FakeBroker-Demo"
PASSWORD = SecretValue("not-a-real-password")
COMMENT = "tia:ABCDEFGHIJKL"
MAGIC = 260101


def fx_info(**overrides: Any) -> BrokerSymbolInfo:
    """Paire de change fictive à 5 décimales : 1 point par lot vaut 1 USD."""
    base = BrokerSymbolInfo(
        name=FX,
        description="Fictitious FX pair",
        path="Test\\FX",
        currency_base="EUR",
        currency_profit="USD",
        currency_margin="EUR",
        digits=5,
        point=Decimal("0.00001"),
        contract_size=Decimal(100000),
        tick_size=Decimal("0.00001"),
        tick_value=Decimal(1),
        volume_min=Decimal("0.01"),
        volume_max=Decimal(50),
        volume_step=Decimal("0.01"),
        stops_level_points=10,
        freeze_level_points=5,
        trade_mode=4,
        execution_mode_raw=2,
        filling_flags_raw=3,
        expiration_flags_raw=15,
        order_flags_raw=127,
        calc_mode_raw=0,
        spread_points=10,
        spread_floating=True,
        margin_initial=Decimal(0),
        margin_maintenance=Decimal(0),
        swap_long=Decimal(-5),
        swap_short=Decimal(1),
        swap_mode=1,
        swap_rollover3days_raw=3,
        visible=True,
    )
    return replace(base, **overrides)


def fx_symbol(**overrides: Any) -> FakeSymbol:
    sessions = overrides.pop("trade_sessions", None)
    margin = overrides.pop("margin_per_lot", Decimal(1000))
    commission = overrides.pop("commission_per_lot", Decimal(0))
    return_allowed = overrides.pop("return_filling_allowed", None)
    return FakeSymbol(
        info=fx_info(**overrides),
        margin_per_lot=margin,
        commission_per_lot=commission,
        trade_sessions=sessions,
        return_filling_allowed=return_allowed,
    )


def gold_symbol() -> FakeSymbol:
    """Métal fictif à 2 décimales, 100 unités par lot : 0,01 de mouvement par lot vaut 1 USD."""
    return FakeSymbol(
        info=fx_info(
            name=GOLD,
            description="Fictitious metal",
            path="Test\\Metals",
            currency_base="XAU",
            currency_margin="XAU",
            digits=2,
            point=Decimal("0.01"),
            contract_size=Decimal(100),
            tick_size=Decimal("0.01"),
            tick_value=Decimal(1),
            stops_level_points=0,
            freeze_level_points=0,
            calc_mode_raw=2,
            swap_mode=4,
            swap_long=Decimal("-2.5"),
            swap_short=Decimal("0.5"),
        ),
        margin_per_lot=Decimal(2000),
    )


def weekday_sessions() -> tuple[FakeSession, ...]:
    """Du lundi au vendredi, 00:05 à 23:55 heure du serveur (fictif)."""
    return tuple(FakeSession(day=d, start_minute=5, end_minute=1435) for d in range(1, 6))


def account(**overrides: Any) -> FakeAccount:
    base = FakeAccount(login=LOGIN, server=SERVER, balance=Decimal(100))
    return replace(base, **overrides)


def make_broker(
    clock: FixedClock | None = None,
    *,
    symbols: tuple[FakeSymbol, ...] | None = None,
    connect: bool = True,
    **kwargs: Any,
) -> FakeBroker:
    acc = kwargs.pop("account", None) or account()
    broker = FakeBroker(
        clock=clock or FixedClock(START),
        account=acc,
        symbols=symbols if symbols is not None else (fx_symbol(),),
        server_offset_seconds=OFFSET_SECONDS,
        **kwargs,
    )
    if connect:
        broker.connect(LOGIN, SERVER, PASSWORD)
    return broker


def quote(broker: FakeBroker, bid: str, ask: str, symbol: str = FX) -> None:
    broker.push_tick(symbol, Decimal(bid), Decimal(ask))


def market(
    order_type: BrokerOrderType,
    volume: str = "0.01",
    *,
    symbol: str = FX,
    sl: str | None = None,
    tp: str | None = None,
    **kwargs: Any,
) -> BrokerRequest:
    return BrokerRequest(
        action=TradeAction.DEAL,
        symbol=symbol,
        order_type=order_type,
        volume=Decimal(volume),
        stop_loss=Decimal(sl) if sl else None,
        take_profit=Decimal(tp) if tp else None,
        magic=kwargs.pop("magic", MAGIC),
        comment=kwargs.pop("comment", COMMENT),
        filling=kwargs.pop("filling", FillingPolicy.FOK),
        **kwargs,
    )


def close(position_ticket: int, order_type: BrokerOrderType, volume: str, **kwargs: Any) -> BrokerRequest:
    return market(order_type, volume, position_ticket=position_ticket, **kwargs)
