"""Rapport quotidien de qualité de la collecte (jalon 1.5, AC1-21) : propre à la collecte (aucun import du
laboratoire), lu dans le magasin pour un jour UTC, un compte et une provenance nommée.

Par symbole : nombre de ticks et de barres, ticks à spread nul ou négatif, plus long silence entre deux ticks, barres
sans tick, barres « aberrantes » (amplitude supérieure à ``spike_factor`` fois la médiane du jour), trous classés.
Le rapport porte la provenance : un rapport sur des données ``SIMULATED`` n'est jamais une mesure XM.
"""

from __future__ import annotations

import itertools
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from statistics import median
from typing import Any

from traderia.core.contracts import DataOrigin
from traderia.storage.market import MarketStore

from .coverage import CoverageLedger, Window
from .gaps import GapKind, MarketHours, bar_gaps


@dataclass(frozen=True, slots=True)
class SymbolQuality:
    symbol: str
    ticks: int
    non_positive_spread_ticks: int
    longest_tick_silence_seconds: float | None
    bars: int
    bars_without_ticks: int
    spike_bars: int
    gap_minutes: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class QualityReport:
    day: date
    account_ref: str
    data_origin: DataOrigin
    generated_at: datetime
    symbols: tuple[SymbolQuality, ...]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.update(
            day=self.day.isoformat(), data_origin=self.data_origin.value, generated_at=self.generated_at.isoformat()
        )
        return data


def _symbol_quality(
    store: MarketStore,
    ledger: CoverageLedger,
    *,
    origin: DataOrigin,
    account_ref: str,
    symbol: str,
    span: Window,
    hours: MarketHours,
    spike_factor: Decimal,
) -> SymbolQuality:
    params = [origin.value, account_ref, symbol, span.start, span.end]
    where = "data_origin = ? AND account_ref = ? AND symbol = ? AND {col} >= ? AND {col} < ?"
    with store.connect() as connection:
        ticks = connection.execute(
            f"SELECT time_utc, bid, ask FROM ticks WHERE {where.format(col='time_utc')} ORDER BY time_msc, seq_in_msc",  # noqa: S608 - texte fixe
            params,
        ).fetchall()
        bars = connection.execute(
            f"SELECT high, low, tick_volume FROM bars WHERE timeframe = 'M1' AND {where.format(col='open_time_utc')}",  # noqa: S608 - texte fixe
            params,
        ).fetchall()
    silences = [(b[0] - a[0]).total_seconds() for a, b in itertools.pairwise(ticks)]
    ranges = [Decimal(h) - Decimal(lo) for h, lo, _ in bars]
    typical = median(ranges) if ranges else Decimal(0)
    gaps: dict[str, int] = {kind.value: 0 for kind in GapKind}
    for gap in bar_gaps(store, ledger, origin=origin, account_ref=account_ref, symbol=symbol, span=span, hours=hours):
        gaps[gap.kind.value] += gap.minutes
    return SymbolQuality(
        symbol=symbol,
        ticks=len(ticks),
        non_positive_spread_ticks=sum(1 for _, bid, ask in ticks if ask <= bid),
        longest_tick_silence_seconds=max(silences) if silences else None,
        bars=len(bars),
        bars_without_ticks=sum(1 for *_, volume in bars if volume == 0),
        spike_bars=sum(1 for r in ranges if typical > 0 and r > spike_factor * typical),
        gap_minutes=gaps,
    )


def daily_report(
    store: MarketStore,
    ledger: CoverageLedger,
    *,
    day: date,
    origin: DataOrigin,
    account_ref: str,
    symbols: tuple[str, ...],
    hours: MarketHours,
    generated_at: datetime,
    spike_factor: Decimal = Decimal(10),
) -> QualityReport:
    start = datetime.combine(day, time(0), tzinfo=UTC)
    span = Window(start, start + timedelta(days=1))
    return QualityReport(
        day=day,
        account_ref=account_ref,
        data_origin=origin,
        generated_at=generated_at,
        symbols=tuple(
            _symbol_quality(
                store,
                ledger,
                origin=origin,
                account_ref=account_ref,
                symbol=symbol,
                span=span,
                hours=hours,
                spike_factor=spike_factor,
            )
            for symbol in symbols
        ),
    )
