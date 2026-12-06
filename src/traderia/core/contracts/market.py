"""Données de marché collectées sur le compte XM : caractéristiques des symboles, ticks, barres, spreads,
calendrier économique et horloge du serveur. Le stockage en Parquet suit exactement ces champs."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal

from pydantic import Field, model_validator

from .base import AccountRef, ContractModel, NonNegativeDecimal, PositiveDecimal, Symbol, UtcDatetime
from .enums import AssetClass, DataOrigin


class SymbolSpec(ContractModel):
    """Caractéristiques d'un symbole lues dans MT5 (symbol_info), relevées chaque jour et à chaque changement."""

    account_ref: AccountRef
    server: Annotated[str, Field(min_length=1, max_length=64)]
    captured_at: UtcDatetime
    symbol: Symbol
    description: Annotated[str, Field(max_length=200)] = ""
    path: Annotated[str, Field(max_length=200)] = ""
    asset_class: AssetClass = AssetClass.OTHER
    currency_base: Annotated[str, Field(max_length=8)]
    currency_profit: Annotated[str, Field(max_length=8)]
    currency_margin: Annotated[str, Field(max_length=8)]
    digits: Annotated[int, Field(ge=0, le=10)]
    point: PositiveDecimal
    contract_size: PositiveDecimal
    tick_size: PositiveDecimal
    tick_value: NonNegativeDecimal
    volume_min: PositiveDecimal
    volume_max: PositiveDecimal
    volume_step: PositiveDecimal
    stops_level_points: Annotated[int, Field(ge=0)]
    freeze_level_points: Annotated[int, Field(ge=0)]
    trade_mode: Annotated[int, Field(ge=0)]  # SYMBOL_TRADE_MODE de MT5
    spread_points_current: Annotated[int, Field(ge=0)]
    spread_floating: bool
    margin_initial: NonNegativeDecimal
    margin_maintenance: NonNegativeDecimal
    swap_long: Decimal
    swap_short: Decimal
    swap_mode: Annotated[int, Field(ge=0)]
    visible: bool
    data_origin: DataOrigin

    @model_validator(mode="after")
    def _coherence(self) -> SymbolSpec:
        if self.volume_min > self.volume_max:
            raise ValueError("volume_min > volume_max")
        if self.data_origin not in (DataOrigin.XM_DEMO, DataOrigin.XM_REAL):
            raise ValueError("une caractéristique de symbole collectée vient d'un compte XM")
        return self


class Tick(ContractModel):
    account_ref: AccountRef
    symbol: Symbol
    time_msc: Annotated[int, Field(gt=0)]  # heure du serveur, millisecondes (brute, pour audit)
    time_utc: UtcDatetime  # convertie avec le décalage mesuré
    bid: PositiveDecimal
    ask: PositiveDecimal
    last: Decimal | None = None
    volume: Decimal | None = None
    flags: Annotated[int, Field(ge=0)]
    data_origin: DataOrigin

    @model_validator(mode="after")
    def _coherence(self) -> Tick:
        if self.ask < self.bid:
            raise ValueError("ask < bid")
        return self


class Bar(ContractModel):
    account_ref: AccountRef
    symbol: Symbol
    timeframe: Literal["M1", "M5", "M15", "H1", "D1"]
    open_time_utc: UtcDatetime
    open: PositiveDecimal
    high: PositiveDecimal
    low: PositiveDecimal
    close: PositiveDecimal
    tick_volume: Annotated[int, Field(ge=0)]
    spread_points: Annotated[int, Field(ge=0)]
    real_volume: Annotated[int, Field(ge=0)] = 0
    data_origin: DataOrigin

    @model_validator(mode="after")
    def _coherence(self) -> Bar:
        if not (self.low <= min(self.open, self.close) and self.high >= max(self.open, self.close)):
            raise ValueError("barre incohérente (high/low)")
        return self


class SpreadSample(ContractModel):
    account_ref: AccountRef
    symbol: Symbol
    sampled_at: UtcDatetime
    bid: PositiveDecimal
    ask: PositiveDecimal
    spread_points: Annotated[int, Field(ge=0)]
    data_origin: DataOrigin


class CalendarEvent(ContractModel):
    """Événement du calendrier économique de MetaTrader, exporté par le gardien MQL5."""

    value_id: Annotated[int, Field(gt=0)]
    event_id: Annotated[int, Field(gt=0)]
    country_code: Annotated[str, Field(max_length=8)]
    currency: Annotated[str, Field(max_length=8)]
    name: Annotated[str, Field(max_length=200)]
    importance: Literal["NONE", "LOW", "MODERATE", "HIGH"]
    time_utc: UtcDatetime
    actual: Decimal | None = None
    forecast: Decimal | None = None
    previous: Decimal | None = None
    revised_previous: Decimal | None = None
    unit: Annotated[str, Field(max_length=32)] = ""
    captured_at: UtcDatetime
    source: Literal["MQL5_CALENDAR"] = "MQL5_CALENDAR"


class ServerClockSample(ContractModel):
    account_ref: AccountRef
    measured_at_utc: UtcDatetime
    server_time_raw: Annotated[int, Field(gt=0)]  # secondes, heure du serveur telle que MT5 la donne
    offset_seconds: int  # heure serveur - UTC, arrondie au quart d'heure
