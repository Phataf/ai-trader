"""Flux d'événements du backtest et vue arrêtée à l'instant courant (aucune information future).

Une barre n'est connue qu'à sa **clôture** (``open_time_utc`` + durée), comme dans le magasin de marché
(``available_at``). La stratégie ne voit les données qu'à travers une ``MarketView`` dont l'instant ne dépasse jamais
celui du moteur ; une barre d'une unité de temps plus longue, agrégée depuis l'unité d'exécution, n'est connue qu'à la
fin de sa période (H-BT-06 : périodes alignées sur l'époque UTC ; la journée suit le ``ServerDay`` de la demande, de
0 h à 24 h UTC par défaut ; le jour du serveur XM n'est pas mesuré).

Les trous de données (barre absente entre deux barres) sont relevés tels quels, jamais comblés.
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final

from traderia.core.contracts import Bar, DataOrigin, Tick
from traderia.core.contracts.lab import DatasetRef
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import Clock
from traderia.lab.data import DatasetCatalog
from traderia.lab.registry.server_day import UTC_MIDNIGHT, ServerDay
from traderia.lab.research_period import PERIOD_REFUSALS, reaches_sealed_days
from traderia.storage.market import TIMEFRAMES

from .errors import BacktestError, LookAheadError

TIMEFRAME_ORDER: Final[tuple[Timeframe, ...]] = ("M1", "M5", "M15", "H1", "D1")
DUCKDB_MEMORY_LIMIT: Final = "2GB"
"""Plafond mémoire de la lecture DuckDB d'un jeu (plan 2.3 § 2.1)."""


def step_of(timeframe: Timeframe) -> timedelta:
    return TIMEFRAMES[timeframe]


def close_time(bar: Bar) -> datetime:
    """Instant où la barre devient connue : sa clôture."""
    return bar.open_time_utc + step_of(bar.timeframe)


@dataclass(frozen=True, slots=True)
class DataGap:
    """Barres absentes entre deux barres consécutives d'une série (week-end compris : rien n'est supposé)."""

    symbol: str
    timeframe: Timeframe
    after: datetime  # clôture de la dernière barre présente
    resumes: datetime  # ouverture de la barre suivante
    missing_bars: int


class BarSeries:
    """Barres d'un symbole dans une unité de temps, triées, d'une seule provenance."""

    def __init__(self, bars: Sequence[Bar], *, available: Sequence[datetime] | None = None) -> None:
        if not bars:
            raise BacktestError("série vide")
        first = bars[0]
        self.symbol: str = first.symbol
        self.timeframe: Timeframe = first.timeframe
        self.data_origin: DataOrigin = first.data_origin
        previous: datetime | None = None
        for bar in bars:
            if (bar.symbol, bar.timeframe, bar.data_origin) != (self.symbol, self.timeframe, self.data_origin):
                raise BacktestError("une série porte un seul symbole, une seule unité de temps et une provenance")
            if previous is not None and bar.open_time_utc <= previous:
                raise BacktestError(f"série {self.symbol} {self.timeframe} non triée ou en double")
            previous = bar.open_time_utc
        self.bars: tuple[Bar, ...] = tuple(bars)
        self.available: tuple[datetime, ...] = (
            tuple(available) if available is not None else tuple(close_time(b) for b in bars)
        )
        if len(self.available) != len(self.bars):
            raise BacktestError("une disponibilité par barre")
        for bar, known in zip(self.bars, self.available, strict=True):
            if known < close_time(bar):
                raise LookAheadError("une barre ne peut être connue avant sa clôture")

    def visible_count(self, at: datetime) -> int:
        return bisect_right(self.available, at)

    def gaps(self) -> list[DataGap]:
        """Trous de la série, mesurés au pas fixe de son unité. Le moteur ne le demande qu'à la série d'exécution : sur
        des ``D1`` agrégées, une journée de 25 heures ferait un faux trou d'une heure."""
        step = step_of(self.timeframe)
        found = []
        for before, after in zip(self.bars, self.bars[1:], strict=False):
            expected = before.open_time_utc + step
            if after.open_time_utc > expected:
                missing = (after.open_time_utc - expected) // step
                found.append(DataGap(self.symbol, self.timeframe, expected, after.open_time_utc, missing))
        return found


def _period_start(moment: datetime, step: timedelta) -> datetime:
    seconds = int(step.total_seconds())
    epoch = int(moment.timestamp())
    return datetime.fromtimestamp(epoch - epoch % seconds, tz=moment.tzinfo)


def aggregate(series: BarSeries, timeframe: Timeframe, server_day: ServerDay = UTC_MIDNIGHT) -> BarSeries:
    """Barres d'une unité de temps plus longue, formées des barres de ``series`` (H-BT-06). Une barre agrégée est
    connue à la fin de sa période, même s'il y manque des barres ; son spread est le plus large de ses composantes
    (choix prudent). Une barre ``D1`` suit ``server_day`` et n'est connue qu'à la fin réelle de sa journée, même quand
    un changement d'heure la fait durer 25 heures."""
    base, target = step_of(series.timeframe), step_of(timeframe)
    if target < base or target % base:
        raise BacktestError(f"{timeframe} n'est pas un multiple de {series.timeframe}")
    if target == base:
        return series
    daily = timeframe == "D1"
    groups: dict[datetime, list[Bar]] = {}
    for bar in series.bars:
        opened = bar.open_time_utc
        start = server_day.start_of(opened) if daily else _period_start(opened, target)
        groups.setdefault(start, []).append(bar)
    bars = []
    for start, members in groups.items():
        bars.append(
            Bar(
                account_ref=members[0].account_ref,
                symbol=series.symbol,
                timeframe=timeframe,
                open_time_utc=start,
                open=members[0].open,
                high=max(m.high for m in members),
                low=min(m.low for m in members),
                close=members[-1].close,
                tick_volume=sum(m.tick_volume for m in members),
                spread_points=max(m.spread_points for m in members),
                real_volume=sum(m.real_volume for m in members),
                data_origin=series.data_origin,
            )
        )
    return BarSeries(bars, available=[server_day.known_at(start) for start in groups] if daily else None)


QuoteSource = Callable[[str, datetime], Tick | None]
"""Cotation exécutable d'un symbole à un instant ; ``BacktestEngine.quotes`` la tire de la dernière barre close."""


class MarketView:
    """Ce que la stratégie peut lire à l'instant ``now`` : les barres closes à cet instant et, si l'appelant en fournit
    une source, la cotation exécutable à cet instant ; rien d'autre. Sans source, aucune cotation : une stratégie qui
    s'ancre sur l'exécution n'entre pas."""

    __slots__ = ("_now", "_quotes", "_series")

    def __init__(
        self, series: Mapping[tuple[str, Timeframe], BarSeries], now: datetime, quotes: QuoteSource | None = None
    ) -> None:
        self._series = series
        self._now = now
        self._quotes = quotes

    @property
    def now(self) -> datetime:
        return self._now

    @property
    def symbols(self) -> tuple[str, ...]:
        return tuple(sorted({symbol for symbol, _ in self._series}))

    def timeframes(self, symbol: str) -> tuple[Timeframe, ...]:
        return tuple(tf for tf in TIMEFRAME_ORDER if (symbol, tf) in self._series)

    def bars(self, symbol: str, timeframe: Timeframe, count: int | None = None) -> tuple[Bar, ...]:
        """Les ``count`` dernières barres closes (toutes si ``count`` est absent), de la plus ancienne à la plus
        récente."""
        series = self._series.get((symbol, timeframe))
        if series is None:
            raise BacktestError(f"série absente : {symbol} {timeframe}")
        end = series.visible_count(self._now)
        start = 0 if count is None else max(0, end - count)
        return series.bars[start:end]

    def quote(self, symbol: str) -> Tick | None:
        """La cotation de la source à ``now``. Une cotation datée après ``now`` arrête le backtest : une stratégie
        ancrée sur l'exécution l'accepterait (en direct, le tick qui suit la clôture est le bon), et le résultat
        reposerait sur un prix futur."""
        if self._quotes is None:
            return None
        found = self._quotes(symbol, self._now)
        if found is not None and found.time_utc > self._now:
            raise LookAheadError(
                f"cotation {symbol} datée de {found.time_utc.isoformat()} lue à {self._now.isoformat()} : une "
                "cotation de backtest n'est jamais postérieure à l'instant de la décision"
            )
        return found

    def last(self, symbol: str, timeframe: Timeframe) -> Bar | None:
        found = self.bars(symbol, timeframe, 1)
        return found[0] if found else None


def build_series(
    bars: Iterable[Bar], timeframes: Iterable[Timeframe] = (), server_day: ServerDay = UTC_MIDNIGHT
) -> dict[tuple[str, Timeframe], BarSeries]:
    """Séries par symbole dans l'unité des barres, plus les unités plus longues demandées (agrégées)."""
    by_key: dict[tuple[str, Timeframe], list[Bar]] = {}
    for bar in bars:
        by_key.setdefault((bar.symbol, bar.timeframe), []).append(bar)
    series: dict[tuple[str, Timeframe], BarSeries] = {}
    for key, items in sorted(by_key.items()):
        series[key] = BarSeries(sorted(items, key=lambda b: b.open_time_utc))
    if len({tf for _, tf in series}) > 1:
        raise BacktestError("une seule unité d'exécution ; les autres unités sont agrégées")
    for (symbol, _), base in list(series.items()):
        for timeframe in timeframes:
            series.setdefault((symbol, timeframe), aggregate(base, timeframe, server_day))
    return series


def _select(
    catalog: DatasetCatalog,
    ref: DatasetRef,
    *,
    columns: str,
    order: str,
    start: datetime,
    end: datetime,
    clock: Clock,
    symbols: Sequence[str] = (),
) -> list[tuple[Any, ...]]:
    """Colonnes demandées des barres d'une version exacte du catalogue, de provenance nommée, entièrement comprises dans
    ``[start, end)``. L'intégrité est vérifiée avant toute lecture."""
    descriptor = catalog.get(ref.dataset_id, ref.version)
    if descriptor.kind != "BARS":
        raise BacktestError("le backtest lit des barres")
    expected = (descriptor.content_sha256, descriptor.data_origin, descriptor.price_source)
    if expected != (ref.content_sha256, ref.data_origin, ref.price_source):
        raise BacktestError("le jeu du catalogue ne correspond pas à la référence de l'expérience")
    if end <= start:
        raise BacktestError("fenêtre de lecture vide")
    store = catalog.market_store(ref.dataset_id, ref.version, clock)  # vérifie les empreintes
    where = "data_origin = ? AND open_time_utc >= ? AND available_at <= ?"
    params: list[object] = [ref.data_origin.value, start, end]
    if symbols:
        where += " AND symbol IN (SELECT unnest(?))"
        params.append(list(symbols))
    with store.connect() as connection:
        connection.execute(f"SET memory_limit = '{DUCKDB_MEMORY_LIMIT}'")
        query = f"SELECT {columns} FROM bars WHERE {where} ORDER BY {order}"  # noqa: S608
        return connection.execute(query, params).fetchall()  # clauses fixes ; toutes les valeurs sont liées


def dataset_open_times(
    catalog: DatasetCatalog, ref: DatasetRef, *, start: datetime, end: datetime, clock: Clock, symbol: str
) -> list[datetime]:
    """Heures d'ouverture des barres d'un instrument, sans aucune colonne de prix : de quoi compter les jours d'un
    segment scellé sans le lire."""
    rows = _select(
        catalog,
        ref,
        columns="DISTINCT open_time_utc",
        order="open_time_utc",
        start=start,
        end=end,
        clock=clock,
        symbols=(symbol,),
    )
    return [row[0] for row in rows]


def load_dataset_bars(
    catalog: DatasetCatalog,
    ref: DatasetRef,
    *,
    start: datetime,
    end: datetime,
    clock: Clock,
    symbols: Sequence[str] = (),
) -> list[Bar]:
    """Barres d'une version exacte du catalogue, de provenance nommée, entièrement comprises dans ``[start, end)`` :
    ouvertes à ``start`` ou après, closes à ``end`` au plus tard. L'intégrité est vérifiée avant toute lecture.
    Aucun prix de marché n'est lu après la période de recherche ; ``dataset_open_times`` compte les jours sans prix."""
    if reaches_sealed_days((ref.data_origin,), end):
        raise BacktestError(PERIOD_REFUSALS["SEALED_DAYS"])
    columns = "account_ref, symbol, timeframe, open_time_utc, open, high, low, close, tick_volume, spread_points"
    rows = _select(
        catalog,
        ref,
        columns=f"{columns}, real_volume",
        order="symbol, open_time_utc",
        start=start,
        end=end,
        clock=clock,
        symbols=symbols,
    )
    return [
        Bar(
            account_ref=row[0],
            symbol=row[1],
            timeframe=row[2],
            open_time_utc=row[3],
            open=row[4],
            high=row[5],
            low=row[6],
            close=row[7],
            tick_volume=row[8],
            spread_points=row[9],
            real_volume=row[10],
            data_origin=ref.data_origin,
        )
        for row in rows
    ]
