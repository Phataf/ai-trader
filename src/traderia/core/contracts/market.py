"""Données de marché collectées sur le compte XM : caractéristiques des symboles, ticks, barres, spreads,
calendrier économique et horloge du serveur. Le stockage en Parquet suit exactement ces champs.

Calendrier officiel intérimaire (ADR 0046) : publications programmées saisies à la main à partir des calendriers des
producteurs, provenance externe (``EXTERNAL_HISTORICAL``, ``untrusted``), jamais XM. ``CalendarEvent`` reste réservé
au calendrier MQL5."""

from __future__ import annotations

from datetime import date, time, timedelta
from decimal import Decimal
from typing import Annotated, ClassVar, Final, Literal
from uuid import UUID

from pydantic import Field, model_validator

from .base import (
    AccountRef,
    ContractModel,
    CurrencyCode,
    NonNegativeDecimal,
    PositiveDecimal,
    Sha256Hex,
    Slug,
    Symbol,
    UtcDatetime,
    Version,
)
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


# --- calendrier officiel intérimaire (ADR 0046) -----------------------------------------------------------------------

CalendarProducer = Literal[
    "BLS", "FED", "ECB", "EUROSTAT", "BEA", "CENSUS", "DOL", "DESTATIS", "ISM", "SPGLOBAL", "IFO", "ZEW"
]
CalendarRegion = Literal["US", "EA", "DE"]
CalendarCategory = Literal[
    "US_EMPLOYMENT",
    "US_CPI",
    "US_PPI",
    "FOMC_DECISION",
    "FOMC_MINUTES",
    "FED_CHAIR_TESTIMONY",
    "ECB_DECISION",
    "ECB_ACCOUNT",
    "EA_HICP_FLASH",
    "EA_GDP_FLASH",
    "EA_UNEMPLOYMENT",
    "US_PCE",
    "US_GDP",
    "US_RETAIL_SALES",
    "US_JOBLESS_CLAIMS",
    "DE_CPI_PRELIMINARY",
    "DE_GDP_FLASH",
    "US_ISM_MANUFACTURING",
    "US_ISM_SERVICES",
    "PMI_FLASH_US",
    "PMI_FLASH_EA",
    "DE_IFO",
    "DE_ZEW",
    "UNSCHEDULED_STATEMENTS",
]
ReleaseImportance = Literal["LOW", "MODERATE", "HIGH"]
TimePrecision = Literal["EXACT", "RANGE", "DAY"]
CoverageStatus = Literal["COVERED", "RESIDUAL_RISK"]
ScheduleKind = Literal["OFFICIAL_SCHEDULE", "PUBLISHER_SCHEDULE"]
IANA_TIME_ZONE_PATTERN: Final = r"^[A-Za-z][A-Za-z0-9_+\-]*(/[A-Za-z0-9_+\-]+)*$"
IanaTimeZone = Annotated[str, Field(min_length=3, max_length=64, pattern=IANA_TIME_ZONE_PATTERN)]

UNSCHEDULED_STATEMENTS: Final = "UNSCHEDULED_STATEMENTS"
"""Déclarations non programmées : aucune publication possible, toujours un risque résiduel signé (ADR 0046, § 5)."""
CALENDAR_CATEGORY_SCOPE: Final[dict[str, tuple[str, str]]] = {
    "US_EMPLOYMENT": ("BLS", "US"),
    "US_CPI": ("BLS", "US"),
    "US_PPI": ("BLS", "US"),
    "FOMC_DECISION": ("FED", "US"),
    "FOMC_MINUTES": ("FED", "US"),
    "FED_CHAIR_TESTIMONY": ("FED", "US"),
    "ECB_DECISION": ("ECB", "EA"),
    "ECB_ACCOUNT": ("ECB", "EA"),
    "EA_HICP_FLASH": ("EUROSTAT", "EA"),
    "EA_GDP_FLASH": ("EUROSTAT", "EA"),
    "EA_UNEMPLOYMENT": ("EUROSTAT", "EA"),
    "US_PCE": ("BEA", "US"),
    "US_GDP": ("BEA", "US"),
    "US_RETAIL_SALES": ("CENSUS", "US"),
    "US_JOBLESS_CLAIMS": ("DOL", "US"),
    "DE_CPI_PRELIMINARY": ("DESTATIS", "DE"),
    "DE_GDP_FLASH": ("DESTATIS", "DE"),
    "US_ISM_MANUFACTURING": ("ISM", "US"),
    "US_ISM_SERVICES": ("ISM", "US"),
    "PMI_FLASH_US": ("SPGLOBAL", "US"),
    "PMI_FLASH_EA": ("SPGLOBAL", "EA"),
    "DE_IFO": ("IFO", "DE"),
    "DE_ZEW": ("ZEW", "DE"),
}
"""Producteur et région de chaque catégorie programmée (liste fermée de l'ADR 0046, § 5)."""
PRIVATE_SCHEDULE_PUBLISHERS: Final = frozenset({"ISM", "SPGLOBAL", "IFO", "ZEW"})
"""Éditeurs privés de leur propre indice : ``PUBLISHER_SCHEDULE``, jamais ``OFFICIAL_SCHEDULE`` (ADR 0046, § 1)."""
REGION_CURRENCY: Final[dict[str, str]] = {"US": "USD", "EA": "EUR", "DE": "EUR"}
MAX_RELEASE_LIST_VALIDITY: Final = timedelta(days=93)
"""Une version de la liste vaut au plus un trimestre (ADR 0046, § 2)."""
MIN_DAY_WINDOW: Final = timedelta(hours=23)
MAX_DAY_WINDOW: Final = timedelta(hours=25)


class ScheduledRelease(ContractModel):
    """Publication programmée d'un producteur (ADR 0046, § 2 et 7). Les heures locales sont celles publiées, dans le
    fuseau IANA de l'éditeur ; la concordance avec la fenêtre UTC est vérifiée par le producteur avec ``tzdata``."""

    release_key: Slug
    category: CalendarCategory
    producer: CalendarProducer
    region: CalendarRegion
    currency: CurrencyCode
    name: Annotated[str, Field(min_length=1, max_length=200)]
    importance: ReleaseImportance
    time_precision: TimePrecision
    local_date: date
    local_start: time | None = None
    local_end: time | None = None
    time_zone: IanaTimeZone
    window_start_utc: UtcDatetime
    window_end_utc: UtcDatetime

    @model_validator(mode="after")
    def _coherence(self) -> ScheduledRelease:
        scope = CALENDAR_CATEGORY_SCOPE.get(self.category)
        if scope is None:
            raise ValueError(f"{UNSCHEDULED_STATEMENTS} ne contient aucune publication")
        if (self.producer, self.region) != scope:
            raise ValueError(f"{self.category} est publiée par {scope[0]} pour la région {scope[1]}")
        if self.currency != REGION_CURRENCY[self.region]:
            raise ValueError(f"la région {self.region} a pour devise {REGION_CURRENCY[self.region]}")
        if self.window_end_utc < self.window_start_utc:
            raise ValueError("la fenêtre finit avant de commencer")
        span = self.window_end_utc - self.window_start_utc
        match self.time_precision:
            case "EXACT":
                if self.local_start is None or self.local_end is not None or span:
                    raise ValueError("EXACT : une heure publiée seule et une fenêtre de durée nulle")
            case "RANGE":
                if self.local_start is None or self.local_end is None or not self.local_start < self.local_end:
                    raise ValueError("RANGE : deux heures publiées, la première avant la seconde")
                if not span:
                    raise ValueError("RANGE : une fenêtre de durée non nulle")
            case "DAY":
                if self.local_start is not None or self.local_end is not None:
                    raise ValueError("DAY : aucune heure publiée")
                if not MIN_DAY_WINDOW <= span <= MAX_DAY_WINDOW:
                    raise ValueError("DAY : une fenêtre d'un jour civil local (23 à 25 heures)")
        return self


class ScheduleSource(ContractModel):
    """Calendrier d'un producteur, lu par le propriétaire (ADR 0046, § 1 et 2)."""

    producer: CalendarProducer
    source_kind: ScheduleKind
    time_zone: IanaTimeZone
    document_title: Annotated[str, Field(min_length=1, max_length=300)]
    document_published_on: date
    read_by_owner_on: date
    rights_note: Annotated[str, Field(min_length=1, max_length=500)]

    @model_validator(mode="after")
    def _kind(self) -> ScheduleSource:
        private = self.producer in PRIVATE_SCHEDULE_PUBLISHERS
        if private and self.source_kind != "PUBLISHER_SCHEDULE":
            raise ValueError(f"{self.producer} publie son propre indice : PUBLISHER_SCHEDULE, jamais officiel")
        if not private and self.source_kind != "OFFICIAL_SCHEDULE":
            raise ValueError(f"{self.producer} est un producteur public : OFFICIAL_SCHEDULE")
        return self


class CategoryCoverage(ContractModel):
    category: CalendarCategory
    status: CoverageStatus


class ScheduledReleaseList(ContractModel):
    """Version de la liste des publications programmées (ADR 0046, § 2). Une liste vide de publications sur une
    période couverte est valable : c'est la couverture déclarée qui fait la validité. La liste n'est jamais une
    mesure XM et ne sert qu'à refuser des entrées."""

    list_id: UUID
    version: Version
    valid_from: UtcDatetime
    valid_until: UtcDatetime
    currencies: Annotated[tuple[CurrencyCode, ...], Field(min_length=1)]
    importance_table_version: Version
    importance_table_sha256: Sha256Hex
    sources: Annotated[tuple[ScheduleSource, ...], Field(min_length=1)]
    coverage: tuple[CategoryCoverage, ...]
    releases: tuple[ScheduledRelease, ...] = ()
    data_origin: DataOrigin = DataOrigin.EXTERNAL_HISTORICAL
    untrusted: Literal[True] = True

    @model_validator(mode="after")
    def _coherence(self) -> ScheduledReleaseList:
        self._check_header()
        self._check_releases()
        return self

    def _check_header(self) -> None:
        if self.data_origin is not DataOrigin.EXTERNAL_HISTORICAL:
            raise ValueError("une liste de publications programmées est EXTERNAL_HISTORICAL, jamais XM ni simulée")
        if self.valid_until <= self.valid_from:
            raise ValueError("valid_until doit suivre valid_from")
        if self.valid_until - self.valid_from > MAX_RELEASE_LIST_VALIDITY:
            raise ValueError("une version de la liste vaut au plus 93 jours")
        if len(set(self.currencies)) != len(self.currencies):
            raise ValueError("devise déclarée deux fois")
        zones = {s.producer: s.time_zone for s in self.sources}
        if len(zones) != len(self.sources):
            raise ValueError("une source par producteur")
        statuses = {c.category: c.status for c in self.coverage}
        expected = {*CALENDAR_CATEGORY_SCOPE, UNSCHEDULED_STATEMENTS}
        if len(statuses) != len(self.coverage) or set(statuses) != expected:
            raise ValueError("la couverture nomme chaque catégorie exactement une fois")
        if statuses[UNSCHEDULED_STATEMENTS] != "RESIDUAL_RISK":
            raise ValueError(f"{UNSCHEDULED_STATEMENTS} reste un risque résiduel signé")

    def _check_releases(self) -> None:
        zones = {s.producer: s.time_zone for s in self.sources}
        statuses = {c.category: c.status for c in self.coverage}
        keys = [r.release_key for r in self.releases]
        if len(set(keys)) != len(keys):
            raise ValueError("clé de publication non unique")
        for r in self.releases:
            if not (self.valid_from <= r.window_start_utc and r.window_end_utc <= self.valid_until):
                raise ValueError(f"{r.release_key} hors de la validité de la liste")
            if r.currency not in self.currencies:
                raise ValueError(f"{r.release_key} : devise {r.currency} non déclarée")
            if r.producer not in zones:
                raise ValueError(f"{r.release_key} : producteur {r.producer} sans source déclarée")
            if r.time_zone != zones[r.producer]:
                raise ValueError(f"{r.release_key} : fuseau différent de celui de sa source")
            if statuses[r.category] != "COVERED":
                raise ValueError(f"{r.release_key} : catégorie {r.category} déclarée RESIDUAL_RISK")
