"""Comptes de jours d'un jeu de barres intrajournalières, avant la période déjà vue : des nombres pour informer le
contrôle à blanc d'un import, jamais une date, une barre ni un prix. Ils ne refusent rien, et rien du laboratoire, des
stratégies ni des variantes ne s'en sert.

- **Porte 2** : ce que ``gate2_region`` compterait, jours du lundi au vendredi en UTC (``gate2_depth``). L'heure UTC
  vient de la convention déclarée à l'import.
- **Journées du serveur** : dates de l'horloge du serveur telle qu'écrite dans l'export, du lundi au vendredi, avant la
  même limite. Le début de journée à 0 h du serveur est supposé, non mesuré : aucun ``ServerDay`` n'est employé. La
  journée pleine a le nombre de barres le plus fréquent (le plus grand à égalité) ; il manque à une journée l'écart avec
  ce nombre, en durée. Les jours de semaine sans aucune barre sont comptés à part, de la première journée du jeu à la
  limite."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Final

import pyarrow.parquet as pq

from traderia.lab.data import LabDataError
from traderia.lab.data.external.h1 import server_time_text
from traderia.lab.registry.gate2_record import GATE2_EXPOSED_FROM
from traderia.lab.validation import TradingCalendar, day_end, day_start

from .gate2_measure import gate2_depth

_SATURDAY: Final = 5
_SHORTFALLS: Final = (timedelta(hours=1), timedelta(hours=4), timedelta(hours=7, minutes=30))


@dataclass(frozen=True, slots=True)
class DayCounts:
    gate_days: int
    server_days: int
    empty_server_days: int
    full_day_bars: int
    full_days: int
    missing_over_1h: int
    missing_over_4h: int
    missing_over_7h30: int


def _gate_days(open_times: Sequence[datetime]) -> int:
    if not open_times:
        return 0
    calendar = TradingCalendar.from_timestamps(open_times)
    start = day_start(calendar.days[0])
    end = min(GATE2_EXPOSED_FROM, day_end(calendar.days[-1]))
    return gate2_depth(calendar, start, end) if start < end else 0


def _weekdays(first: date, limit: date) -> int:
    """Jours du lundi au vendredi de ``[first, limit)``."""
    return sum((first + timedelta(days=offset)).weekday() < _SATURDAY for offset in range((limit - first).days))


def count_days(open_times: Sequence[datetime], server_times: Sequence[datetime], unit: timedelta) -> DayCounts:
    """Comptes des barres d'unité ``unit`` : ``open_times`` en UTC, ``server_times`` à l'heure du serveur, une valeur
    par barre."""
    limit = GATE2_EXPOSED_FROM.date()
    per_day = Counter(
        moment.date() for moment in server_times if moment.date() < limit and moment.weekday() < _SATURDAY
    )
    full_bars, full_days = max(Counter(per_day.values()).items(), key=lambda item: (item[1], item[0]), default=(0, 0))
    over_1h, over_4h, over_7h30 = (
        sum((full_bars - bars) * unit > shortfall for bars in per_day.values()) for shortfall in _SHORTFALLS
    )
    empty = _weekdays(min(server_times).date(), limit) - len(per_day) if server_times else 0
    return DayCounts(
        gate_days=_gate_days(open_times),
        server_days=len(per_day),
        empty_server_days=max(empty, 0),
        full_day_bars=full_bars,
        full_days=full_days,
        missing_over_1h=over_1h,
        missing_over_4h=over_4h,
        missing_over_7h30=over_7h30,
    )


def read_day_counts(server_times_file: Path, unit: timedelta) -> DayCounts:
    """Comptes des barres gardées d'un jeu, lues dans son fichier compagnon des heures du serveur."""
    table = pq.read_table(server_times_file, columns=["open_time_utc", "server_time_raw"])
    server_times = [server_time_text(text) for text in table.column("server_time_raw").to_pylist()]
    readable = [moment for moment in server_times if moment is not None]
    if len(readable) != len(server_times):
        raise LabDataError("heure brute du serveur illisible dans le fichier compagnon")
    return count_days(table.column("open_time_utc").to_pylist(), readable, unit)


__all__ = ["DayCounts", "count_days", "read_day_counts"]
