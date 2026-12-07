"""Données de marché collectées sur le compte XM : caractéristiques des symboles, ticks, barres, spreads,
calendrier économique et horloge du serveur. Le stockage en Parquet suit exactement ces champs."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, ClassVar, Final, Literal

from pydantic import Field, model_validator

from .base import AccountRef, ContractModel, NonNegativeDecimal, PositiveDecimal, Symbol, UtcDatetime
from .enums import AssetClass, CalcMode, DataOrigin, ExecutionMode, ExpirationMode, FillingMode, Weekday

FILLING_FLAGS: Final = ((1, FillingMode.FOK), (2, FillingMode.IOC), (4, FillingMode.BOC))
"""``SYMBOL_FILLING_MODE`` : drapeaux. La politique RETURN n'a pas de drapeau : son usage se décide d'après le mode
d'exécution et ``order_check`` (hypothèse H-SYM-02)."""
EXPIRATION_FLAGS: Final = (
    (1, ExpirationMode.GTC),
    (2, ExpirationMode.DAY),
    (4, ExpirationMode.SPECIFIED),
    (8, ExpirationMode.SPECIFIED_DAY),
)
EXECUTION_MODE_BY_RAW: Final = {
    0: ExecutionMode.REQUEST,
    1: ExecutionMode.INSTANT,
    2: ExecutionMode.MARKET,
    3: ExecutionMode.EXCHANGE,
}
CALC_MODE_BY_RAW: Final = {
    0: CalcMode.FOREX,
    1: CalcMode.FUTURES,
    2: CalcMode.CFD,
    3: CalcMode.CFD_INDEX,
    4: CalcMode.CFD_LEVERAGE,
    5: CalcMode.FOREX_NO_LEVERAGE,
    32: CalcMode.EXCHANGE_STOCKS,
    33: CalcMode.EXCHANGE_FUTURES,
    34: CalcMode.EXCHANGE_FUTURES_FORTS,
    37: CalcMode.EXCHANGE_BONDS,
    38: CalcMode.EXCHANGE_STOCKS_MOEX,
    39: CalcMode.EXCHANGE_BONDS_MOEX,
    64: CalcMode.SERV_COLLATERAL,
}
WEEKDAY_BY_RAW: Final = dict(enumerate(Weekday))
"""``ENUM_DAY_OF_WEEK`` : 0 = dimanche ... 6 = samedi."""
Timeframe = Literal["M1", "M5", "M15", "H1", "D1"]
"""Unités de temps des barres collectées (``Bar.timeframe``, port courtier, laboratoire). Défini une seule fois ici."""


def decode_flags[E](raw: int, table: tuple[tuple[int, E], ...]) -> tuple[E, ...]:
    return tuple(value for bit, value in table if raw & bit)


class TradingSession(ContractModel):
    """Séance de cotation ou de trading, en heure du serveur (minutes depuis minuit, fin exclue)."""

    day: Weekday
    start_minute: Annotated[int, Field(ge=0, lt=1440)]
    end_minute: Annotated[int, Field(gt=0, le=1440)]

    @model_validator(mode="after")
    def _coherence(self) -> TradingSession:
        if self.end_minute <= self.start_minute:
            raise ValueError("une séance finit après son début (MT5 découpe les séances à minuit)")
        return self


SYMBOL_SPEC_ORIGINS: Final = frozenset({DataOrigin.XM_DEMO, DataOrigin.XM_REAL, DataOrigin.SIMULATED})
"""Provenances d'une caractéristique de symbole (ADR 0034, version 2) ; ``EXTERNAL_HISTORICAL`` jamais."""


class SymbolSpec(ContractModel):
    """Caractéristiques d'un symbole lues dans MT5 (``symbol_info`` ; séances exportées par le gardien), relevées chaque
    jour et à chaque changement. Rien n'est codé en dur : chaque valeur brute est conservée à côté de sa forme
    décodée, et les deux doivent concorder."""

    CONTRACT_VERSION: ClassVar[int] = 2  # ADR 0034 : SIMULATED admis en démo ; forme inchangée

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
    execution_mode_raw: Annotated[int, Field(ge=0)]  # SYMBOL_TRADE_EXEMODE
    execution_mode: ExecutionMode
    filling_flags_raw: Annotated[int, Field(ge=0)]  # SYMBOL_FILLING_MODE
    filling_modes: tuple[FillingMode, ...]
    expiration_flags_raw: Annotated[int, Field(ge=0)]  # SYMBOL_EXPIRATION_MODE
    expiration_modes: tuple[ExpirationMode, ...]
    order_flags_raw: Annotated[int, Field(ge=0)]  # SYMBOL_ORDER_MODE (types d'ordres permis)
    calc_mode_raw: Annotated[int, Field(ge=0)]  # SYMBOL_TRADE_CALC_MODE
    calc_mode: CalcMode
    spread_points_current: Annotated[int, Field(ge=0)]
    spread_floating: bool
    margin_initial: NonNegativeDecimal
    margin_maintenance: NonNegativeDecimal
    swap_long: Decimal
    swap_short: Decimal
    swap_mode: Annotated[int, Field(ge=0)]
    swap_rollover3days_raw: Annotated[int, Field(ge=0, le=6)]  # SYMBOL_SWAP_ROLLOVER3DAYS
    swap_triple_day: Weekday
    # séances exportées par le gardien MQL5 : le paquet Python MetaTrader5 ne les expose pas (hypothèse H-SYM-01)
    sessions_source: Literal["MQL5_GUARDIAN", "NOT_COLLECTED"] = "NOT_COLLECTED"
    quote_sessions: tuple[TradingSession, ...] = ()
    trade_sessions: tuple[TradingSession, ...] = ()
    visible: bool
    data_origin: DataOrigin

    @model_validator(mode="after")
    def _coherence(self) -> SymbolSpec:
        if self.volume_min > self.volume_max:
            raise ValueError("volume_min > volume_max")
        if self.data_origin not in SYMBOL_SPEC_ORIGINS:
            raise ValueError(
                "une caractéristique de symbole vient d'un compte XM, ou d'un faux courtier (SIMULATED) ; "
                "jamais d'un historique externe"
            )
        if EXECUTION_MODE_BY_RAW.get(self.execution_mode_raw, ExecutionMode.UNKNOWN) is not self.execution_mode:
            raise ValueError("execution_mode ne correspond pas à la valeur brute")
        if decode_flags(self.filling_flags_raw, FILLING_FLAGS) != self.filling_modes:
            raise ValueError("filling_modes ne correspond pas aux drapeaux bruts")
        if decode_flags(self.expiration_flags_raw, EXPIRATION_FLAGS) != self.expiration_modes:
            raise ValueError("expiration_modes ne correspond pas aux drapeaux bruts")
        if CALC_MODE_BY_RAW.get(self.calc_mode_raw, CalcMode.UNKNOWN) is not self.calc_mode:
            raise ValueError("calc_mode ne correspond pas à la valeur brute")
        if WEEKDAY_BY_RAW[self.swap_rollover3days_raw] is not self.swap_triple_day:
            raise ValueError("swap_triple_day ne correspond pas à la valeur brute")
        collected = self.sessions_source == "MQL5_GUARDIAN"
        if not collected and (self.quote_sessions or self.trade_sessions):
            raise ValueError("des séances non collectées ne peuvent être renseignées")
        return self

    @property
    def accepts_server_side_expiry(self) -> bool:
        """Vrai si un ordre en attente peut porter une échéance précise côté serveur ; sinon le système l'annule."""
        return ExpirationMode.SPECIFIED in self.expiration_modes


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
    timeframe: Timeframe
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
