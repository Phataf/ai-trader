"""Cotations fictives dans les barres d'un jeu ``SIMULATED`` décalé, pour le seul courtier factice.

**Convention inventée.** Le jeu ne dit pas comment le prix a bougé dans une barre. Le trajet est fixé d'avance : trois
segments droits, de l'ouverture au premier extrême, au second, puis à la clôture ; le bas d'abord si la barre monte ou
ne bouge pas, le haut d'abord si elle descend. Une cotation toutes les ``QUOTE_SECONDS``, arrondie au point, jamais hors
de la barre ; demande = offre + spread de la barre. Même jeu, même instant : même cotation dans tous les processus.

Ce trajet n'est pas prudent pour les deux sens à la fois : un achat dans une barre descendante y voit le haut d'abord.
Le banc d'essai, qui compte le stop d'abord, reste la seule référence d'une mesure. Un gain ou une perte obtenus ici ne
sont pas un résultat.

**Jamais lu par une stratégie** : une cotation dans la barre annonce sa suite.

Marché fermé (fin de semaine, de 17 h le vendredi à 17 h le dimanche, à New York) : aucune cotation. Barre absente d'un
marché ouvert, ou instant hors du jeu : erreur, pour qu'une panne ne passe pas pour une fermeture.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from itertools import pairwise
from typing import Final
from zoneinfo import ZoneInfo

from traderia.core.contracts import Bar
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import TIMEFRAME_SECONDS

from .dataset_bars import DatasetBars
from .shifted_bars import shift_of

QUOTE_SECONDS: Final = 2
Quote = tuple[datetime, Decimal, Decimal]
"""Instant UTC, offre, demande."""

_EPOCH: Final = datetime(1970, 1, 1, tzinfo=UTC)
_NEW_YORK: Final = ZoneInfo("America/New_York")
_CLOSE_HOUR: Final = 17
_FRIDAY, _SATURDAY, _SUNDAY = 4, 5, 6


class QuoteSourceError(RuntimeError):
    """Cotations impossibles à rendre : trou, instant hors du jeu, symbole ou point inconnu, fenêtre mal formée."""


def _closed(moment: datetime) -> bool:
    local = moment.astimezone(_NEW_YORK)
    day = local.weekday()
    return (
        day == _SATURDAY
        or (day == _FRIDAY and local.hour >= _CLOSE_HOUR)
        or (day == _SUNDAY and local.hour < _CLOSE_HOUR)
    )


def _path(bar: Bar, point: Decimal, steps: int) -> list[Decimal]:
    """``steps`` offres, de l'ouverture à la clôture, qui touchent les deux extrêmes."""
    extremes = (bar.low, bar.high) if bar.close >= bar.open else (bar.high, bar.low)
    last = steps - 1
    marks = (0, last // 3, 2 * last // 3, last)
    prices = (bar.open, *extremes, bar.close)
    bids = [bar.open]
    for (begin, end), (origin, target) in zip(pairwise(marks), pairwise(prices), strict=True):
        for index in range(begin + 1, end + 1):
            move = (target - origin) * (index - begin) / (end - begin)
            bids.append(origin + (move / point).to_integral_value() * point)
    return bids


class SimulatedQuotes:
    def __init__(self, source: DatasetBars, weeks: int, *, timeframe: Timeframe, points: Mapping[str, Decimal]) -> None:
        if any(point <= 0 for point in points.values()):
            raise QuoteSourceError("valeur du point nulle ou négative")
        self._source, self._shift, self._timeframe, self._points = source, shift_of(weeks), timeframe, dict(points)
        self._step = timedelta(seconds=TIMEFRAME_SECONDS[timeframe])
        self._start, self._end = source.period(timeframe)

    def closed(self, moment: datetime) -> bool:
        """Marché du jeu fermé à cet instant réel : fin de semaine seulement, telle que le jeu décalé la voit."""
        return _closed(moment - self._shift)

    def quotes(self, symbol: str, after: datetime, until: datetime) -> tuple[Quote, ...]:
        """Cotations de ``]after, until]``, dans l'ordre, à leurs instants réels."""
        if after.utcoffset() != timedelta(0) or until.utcoffset() != timedelta(0):
            raise QuoteSourceError("fenêtre de cotations en UTC")
        if until < after:
            raise QuoteSourceError("fenêtre de cotations : la fin vient après le début")
        if symbol not in self._points:
            raise QuoteSourceError(f"symbole sans cotation : {symbol}")
        begin, end = after - self._shift, until - self._shift
        if begin < self._start or end >= self._end:
            raise QuoteSourceError(f"{until.isoformat()} : hors du jeu décalé")
        found: list[Quote] = []
        for bar in self._bars(symbol, begin, end):
            found += [quote for quote in self._inside(bar) if after < quote[0] <= until]
        return tuple(found)

    def _bars(self, symbol: str, begin: datetime, end: datetime) -> list[Bar]:
        """Barres qui couvrent ``[begin, end]``, celle en cours comprise."""
        first, last = self._opening(begin), self._opening(end)
        slots = [first + index * self._step for index in range((last - first) // self._step + 1)]
        read = self._source.closed_bars(symbol, self._timeframe, until=last + self._step, count=len(slots))
        by_opening = {bar.open_time_utc: bar for bar in read}
        for slot in slots:
            if slot not in by_opening and not _closed(slot):
                raise QuoteSourceError(f"trou dans le jeu : barre {symbol} de {(slot + self._shift).isoformat()}")
        return [by_opening[slot] for slot in slots if slot in by_opening]

    def _opening(self, moment: datetime) -> datetime:
        return _EPOCH + self._step * ((moment - _EPOCH) // self._step)

    def _inside(self, bar: Bar) -> list[Quote]:
        point = self._points[bar.symbol]
        spread = bar.spread_points * point
        opened = bar.open_time_utc + self._shift
        bids = _path(bar, point, int(self._step.total_seconds()) // QUOTE_SECONDS)
        return [(opened + timedelta(seconds=QUOTE_SECONDS * i), bid, bid + spread) for i, bid in enumerate(bids)]


__all__ = ["QUOTE_SECONDS", "Quote", "QuoteSourceError", "SimulatedQuotes"]
