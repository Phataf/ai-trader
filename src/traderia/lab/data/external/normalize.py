"""Normalisation vers ``Bar`` (base Bid, comme MetaTrader 5) et retrait borné des barres de remplissage.

**Fusion Bid et Ask** : jointure exacte sur l'horodatage UTC ; une bougie présente d'un seul côté, un ask sous le
bid ou un écart non entier en points est écarté et compté (``RowIssue``), jamais corrigé ni arrondi.

**H-IMPORT-01** : ``spread_points`` = max(ask − bid à l'ouverture, ask − bid à la clôture) / point. Choix prudent : le
moteur applique le spread d'une barre à toute la barre (H-BT-01) et cote une entrée à la clôture. Hypothèse à comparer
au champ ``spread`` des barres XM de démo. Le point est un paramètre explicite, jamais lu dans les données.

**Barres plates des fermetures** : une suite maximale de barres plates (O = H = L = C = clôture précédente) à volume
nul de la source est retirée en entier si elle contient au moins une barre d'un samedi UTC (la fermeture que compte
``OUT_OF_SESSION``) et tient entière entre le vendredi 18:00 UTC et le lundi 00:00 UTC qui l'encadrent. Toute autre
suite plate (jour férié ou marché figé en semaine, suite qui déborde) est conservée en entier et reste signalée par le
contrôle qualité. Limite connue : un jour férié rempli en semaine reste dans le jeu.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Final

from pydantic import ValidationError

from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.market import Timeframe

from ..mt5_csv import RowIssue
from .layouts import SideRow

SATURDAY: Final = 5
SPREAD_RULE: Final = (
    "H-IMPORT-01 : spread en points = max(ask - bid à l'ouverture, ask - bid à la clôture) / point, à comparer au "
    "spread des barres XM de démo"
)
FLAT_RULE: Final = (
    "suites maximales de barres plates (O = H = L = C = clôture précédente) à volume nul, contenant un samedi UTC et "
    "tenant entre le vendredi 18:00 UTC et le lundi 00:00 UTC"
)


@dataclass(slots=True)
class Normalized:
    """Barres dans l'ordre du fichier Bid, avec le volume de la source de chacune (pour reconnaître le remplissage)."""

    bars: list[Bar] = field(default_factory=list)
    volumes: list[Decimal] = field(default_factory=list)
    issues: list[RowIssue] = field(default_factory=list)


def _points(difference: Decimal, point: Decimal) -> int:
    value = difference / point
    if value != value.to_integral_value():
        raise ValueError(f"écart ask - bid non entier en points : {difference}")
    return int(value)


def _bar(
    row: SideRow,
    spread: int,
    *,
    symbol: str,
    timeframe: Timeframe,
    account_ref: str,
    data_origin: DataOrigin,
    ticks_volume: bool,
) -> Bar:
    if ticks_volume and row.volume != row.volume.to_integral_value():
        raise ValueError(f"nombre de ticks non entier : {row.volume}")
    return Bar(
        account_ref=account_ref,
        symbol=symbol,
        timeframe=timeframe,
        open_time_utc=row.at,
        open=row.open,
        high=row.high,
        low=row.low,
        close=row.close,
        tick_volume=int(row.volume) if ticks_volume else 0,
        spread_points=spread,
        data_origin=data_origin,
    )


def _require_point(point: Decimal) -> None:
    if not point.is_finite() or point <= 0:
        raise ValueError("le point de l'instrument est un paramètre explicite et positif")


def merge_bid_ask(
    bid: Sequence[SideRow],
    ask: Sequence[SideRow],
    *,
    symbol: str,
    timeframe: Timeframe,
    account_ref: str,
    point: Decimal,
    data_origin: DataOrigin = DataOrigin.EXTERNAL_HISTORICAL,
    ticks_volume: bool = False,
) -> Normalized:
    _require_point(point)
    by_time: dict[datetime, SideRow] = {}
    for row in ask:
        by_time.setdefault(row.at, row)
    result = Normalized()
    matched: set[datetime] = set()
    for row in bid:
        other = by_time.get(row.at)
        if other is None:
            result.issues.append(RowIssue(row.line, f"bougie Bid orpheline (aucun Ask à {row.at:%Y-%m-%d %H:%M})"))
            continue
        matched.add(row.at)
        try:
            pairs = zip(
                (other.open, other.high, other.low, other.close), (row.open, row.high, row.low, row.close), strict=True
            )
            if any(a < b for a, b in pairs):
                raise ValueError("ask < bid")
            spread = max(_points(other.open - row.open, point), _points(other.close - row.close, point))
            bar = _bar(
                row,
                spread,
                symbol=symbol,
                timeframe=timeframe,
                account_ref=account_ref,
                data_origin=data_origin,
                ticks_volume=ticks_volume,
            )
        except ValidationError as error:
            result.issues.append(RowIssue(row.line, "; ".join(str(e["msg"]) for e in error.errors())))
            continue
        except ValueError as error:
            result.issues.append(RowIssue(row.line, str(error)))
            continue
        result.bars.append(bar)
        result.volumes.append(row.volume)
    for moment, row in by_time.items():
        if moment not in matched:
            result.issues.append(RowIssue(row.line, f"bougie Ask orpheline (aucun Bid à {moment:%Y-%m-%d %H:%M})"))
    return result


def bid_only(
    bid: Sequence[SideRow],
    *,
    symbol: str,
    timeframe: Timeframe,
    account_ref: str,
    data_origin: DataOrigin = DataOrigin.EXTERNAL_HISTORICAL,
    ticks_volume: bool = False,
) -> Normalized:
    """Source au Bid seul : ``spread_points = 0`` (spread non mesuré, signalé par le contrôle qualité)."""
    result = Normalized()
    for row in bid:
        try:
            bar = _bar(
                row,
                0,
                symbol=symbol,
                timeframe=timeframe,
                account_ref=account_ref,
                data_origin=data_origin,
                ticks_volume=ticks_volume,
            )
        except ValidationError as error:
            result.issues.append(RowIssue(row.line, "; ".join(str(e["msg"]) for e in error.errors())))
            continue
        except ValueError as error:
            result.issues.append(RowIssue(row.line, str(error)))
            continue
        result.bars.append(bar)
        result.volumes.append(row.volume)
    return result


def _is_flat(bars: Sequence[Bar], volumes: Sequence[Decimal], index: int) -> bool:
    if index == 0 or volumes[index] != 0:
        return False
    bar = bars[index]
    return bar.open == bar.high == bar.low == bar.close == bars[index - 1].close


def _inside_one_weekend(times: Sequence[datetime]) -> bool:
    saturdays = [moment for moment in times if moment.weekday() == SATURDAY]
    if not saturdays:
        return False
    day = saturdays[0].replace(hour=0, minute=0, second=0, microsecond=0)
    start, end = day - timedelta(hours=6), day + timedelta(days=2)  # vendredi 18:00 UTC, lundi 00:00 UTC
    return all(start <= moment < end for moment in times)


def removable_flat_runs(bars: Sequence[Bar], volumes: Sequence[Decimal]) -> list[range]:
    """Suites que la règle retire, dans l'ordre ; une suite qui déborde ou sans samedi n'y figure jamais."""
    if len(bars) != len(volumes):
        raise ValueError("un volume par barre")
    runs: list[range] = []
    index = 0
    while index < len(bars):
        if not _is_flat(bars, volumes, index):
            index += 1
            continue
        end = index
        while end + 1 < len(bars) and _is_flat(bars, volumes, end + 1):
            end += 1
        run = range(index, end + 1)
        if _inside_one_weekend([bars[i].open_time_utc for i in run]):
            runs.append(run)
        index = end + 1
    return runs


@dataclass(frozen=True, slots=True)
class FlatRemoval:
    kept: list[Bar]
    runs: int
    removed: int
    longest: int

    def describe(self) -> str:
        return (
            f"barres plates des fermetures retirées avant le contrôle qualité : {self.removed} barres en {self.runs} "
            f"suite(s), la plus longue de {self.longest} barres ({FLAT_RULE}) ; le rapport porte sur les barres gardées"
        )


def drop_flat_closed_bars(bars: Sequence[Bar], volumes: Sequence[Decimal]) -> FlatRemoval:
    runs = removable_flat_runs(bars, volumes)
    dropped = {index for run in runs for index in run}
    kept = [bar for index, bar in enumerate(bars) if index not in dropped]
    return FlatRemoval(kept, len(runs), len(dropped), max((len(run) for run in runs), default=0))
