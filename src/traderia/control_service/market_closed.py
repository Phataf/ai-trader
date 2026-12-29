"""Dire si un symbole est fermé **à coup sûr** (ADR 0058, § 6 et § 8).

Le propriétaire demande que le marché fermé soit traité. Au moindre doute, la réponse est non : une fermeture ne se
retient jamais sur un doute.

Tout est requis :

- **un relevé en cours de validité** pour ce symbole (``config.market_sessions``) ;
- **un prix immobile, relu à l'instant.** Un prix neuf prouve que le marché est ouvert, même contre le relevé ; un prix
  qu'on ne relit plus ne prouve rien ;
- **un écart de l'heure du serveur.** Il se mesure (ADR 0055), jamais une constante. ``possible_offsets`` rend ceux qui
  restent possibles ; aucun, et rien n'est sûr. Un marché fermé ne le mesure plus : le dernier mesuré reste possible,
  avec une heure de marge de chaque côté pour un changement d'heure ;
- **aucune séance sur toute la plage que peut alors avoir l'heure du serveur.**

Ce module ne lit ni le courtier ni la base, et ne lève rien : ``seen`` reçoit chaque prix lu par un autre.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, time, timedelta
from typing import Final

from traderia.config.market_sessions import DeclaredSessions
from traderia.core.contracts.enums import Weekday
from traderia.core.ports import Clock, ClockRegressionError

OFFSET_MARGIN: Final = timedelta(hours=1)  # un changement d'heure depuis la dernière mesure
QUIET_SECONDS: Final = 120  # le prix est resté le même au moins ce temps, entre deux lectures
SEEN_WITHIN_SECONDS: Final = 120  # et il a été relu il y a au plus ce temps
REREAD_SECONDS: Final = 60  # un prix attendu se relit au plus une fois par ce temps : le terminal a une limite

_BY_PYTHON_WEEKDAY: Final = (*tuple(Weekday)[1:], Weekday.SUNDAY)  # ``date.weekday()`` : 0 = lundi


@dataclass(frozen=True, slots=True)
class _Price:
    time_msc: int
    since: float  # première lecture de cette heure de prix
    read: float  # dernière lecture


class ClosedForSure:
    """Un compte. Un seul fil."""

    def __init__(
        self,
        declared: Mapping[str, DeclaredSessions],
        *,
        possible_offsets: Callable[[], Collection[int]],
        clock: Clock,
        monotonic: Callable[[], float],
    ) -> None:
        """``declared`` : les symboles de ce compte. ``possible_offsets`` : en secondes, l'avance possible de l'heure du
        serveur sur l'UTC (``TimestampNormalizer.possible_offsets``) ; elle ne lève pas."""
        self._declared = declared
        self._offsets = possible_offsets
        self._clock = clock
        self._monotonic = monotonic
        self._prices: dict[str, _Price] = {}
        self._asked: dict[str, float] = {}  # par symbole, la dernière relecture demandée

    def read_due(self, symbol: str) -> bool:
        """Faut-il relire ce prix pour une sortie qui attend ? Au plus une demande par minute et par symbole, réussie ou
        non ; aucune si un autre vient de le lire. Répondre oui compte la demande."""
        now = self._monotonic()
        price = self._prices.get(symbol)
        lasts = (self._asked.get(symbol), None if price is None else price.read)
        if any(last is not None and now - last < REREAD_SECONDS for last in lasts):
            return False
        self._asked[symbol] = now
        return True

    def seen(self, symbol: str, time_msc: int) -> None:
        """Un prix vient d'être lu : son heure brute, telle que le courtier la donne."""
        now = self._monotonic()
        last = self._prices.get(symbol)
        if last is None or last.time_msc != time_msc:
            self._prices[symbol] = _Price(time_msc, since=now, read=now)
        else:
            self._prices[symbol] = replace(last, read=now)

    def closed(self, symbol: str) -> bool:
        """Faux au moindre doute."""
        declared = self._declared.get(symbol)
        if declared is None or not declared.sessions or not self._quiet(symbol):
            return False
        try:
            now = self._clock.now()
        except ClockRegressionError:
            return False
        if not declared.observed_on <= now.date() <= declared.valid_until:
            return False
        offsets = tuple(self._offsets())
        if not offsets:
            return False
        # l'heure du serveur, écrite comme une date UTC pour se comparer : elle n'a pas de fuseau
        start = now + timedelta(seconds=min(offsets)) - OFFSET_MARGIN
        end = now + timedelta(seconds=max(offsets)) + OFFSET_MARGIN
        return not _a_session_touches(declared, start, end)

    def all_closed(self, symbols: Iterable[str]) -> bool:
        """Tous fermés à coup sûr. Aucun symbole donné : non."""
        asked = tuple(symbols)
        return bool(asked) and all(self.closed(symbol) for symbol in asked)

    def _quiet(self, symbol: str) -> bool:
        price = self._prices.get(symbol)
        if price is None:
            return False
        recent = self._monotonic() - price.read <= SEEN_WITHIN_SECONDS
        return recent and price.read - price.since >= QUIET_SECONDS


def _a_session_touches(declared: DeclaredSessions, start: datetime, end: datetime) -> bool:
    """Une séance du relevé a-t-elle une minute dans [``start``, ``end``] ?"""
    day = start.date()
    while day <= end.date():
        midnight = datetime.combine(day, time(), tzinfo=UTC)
        weekday = _BY_PYTHON_WEEKDAY[day.weekday()]
        for one in declared.sessions:
            opens = midnight + timedelta(minutes=one.start_minute)
            closes = midnight + timedelta(minutes=one.end_minute)
            if one.day is weekday and opens <= end and start < closes:
                return True
        day += timedelta(days=1)
    return False


__all__ = ["OFFSET_MARGIN", "QUIET_SECONDS", "REREAD_SECONDS", "SEEN_WITHIN_SECONDS", "ClosedForSure"]
