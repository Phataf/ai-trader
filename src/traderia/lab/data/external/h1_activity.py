"""Contrôle d'activité 1.0.0 de la règle H1 2.0.0 (§ 4) : paramètres figés sur des jeux FICTIFS, avant tout contrôle du
jeu réel, et jamais retouchés après sa lecture.

- Fenêtres à l'heure du serveur, fin exclue : européenne 07:00-13:00, américaine 14:00-18:00 (texte de la règle).
- Avance minimale d'un décalage sur le suivant : 0,05 de corrélation. Sans elle, une pente régulière « gagne » sur un
  écart d'arrondi ; avec elle, aucun jeu fictif sans forme (bruit, plat, pente) ne conclut.
- Une fenêtre conclut si le même décalage gagne dans au moins quatre semaines d'écart retenues sur cinq.

Jeux fictifs (bosses de Londres, New York et Tokyo, bruit à graine fixe, 2023-2026) : les deux bases sont retrouvées
dans 8 graines sur 8 ; sur davantage de tirages, la base juste est parfois refusée. Avec une clôture de Londres
dominante, la fenêtre américaine ne conclut plus : le contrôle refuse, sans jamais annoncer « Europe de l'Est » à
tort. Une fenêtre 14:00-17:00 y refuse moins, mais annonce plus souvent « New York + 7 h » pour un serveur à heure
fixe ; la changer est une décision du propriétaire.

Limite : le contrôle seul ne sépare pas New York + 7 h d'une heure fixe (UTC+3 a les mêmes heures en semaine
d'écart, UTC+2 est parfois annoncé « New York + 7 h »). Ce sont les ouvertures qui les écartent, tant que les barres
suivent 17:00 à New York. Un serveur à UTC+2 fixe qui n'ouvrirait qu'à son lundi 00:00 peut passer les deux contrôles,
et l'écart de décembre (7 200 s) ne l'exclut pas. Comparer l'activité des semaines ordinaires d'été et d'hiver
l'écarterait : la règle approuvée ne le fait pas.
"""

from __future__ import annotations

import csv
import statistics
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Final

from ..catalog import LabDataError
from .h1 import EASTERN_EUROPE, NEW_YORK_PLUS_7, ServerBase, count_faults, gap_weeks, server_time_text

ACTIVITY_VERSION: Final = "1.0.0"
EUROPEAN_WINDOW: Final = (time(7), time(13))
AMERICAN_WINDOW: Final = (time(14), time(18))
SHIFTS_HOURS: Final = (-1, 0, 1)
MIN_LEAD: Final = 0.05
AGREEING_OUT_OF_FIVE: Final = 4

_QUARTERS: Final = 96
_EARLIEST_CLOSE: Final = time(22, 45)  # dernière barre du vendredi sous l'une ou l'autre base
_HOLIDAYS: Final = frozenset({(12, 25), (1, 1)})
_MATCHES: Final[dict[tuple[int, int], ServerBase]] = {(0, -1): EASTERN_EUROPE, (1, 0): NEW_YORK_PLUS_7}
_SHOWN_SHIFTS: Final = {-1: "-1 h", 0: "0", 1: "+1 h", None: "non concluant"}

Profile = list[float]


@dataclass(frozen=True)
class WindowResult:
    shift: int | None
    agreeing: int
    weeks: int


@dataclass(frozen=True)
class ActivityResult:
    reference_weeks: int
    gap_weeks: int
    excluded_weeks: int
    european: WindowResult
    american: WindowResult

    @property
    def matched(self) -> ServerBase | None:
        """Base dont les deux décalages attendus sont observés ; toute autre combinaison ne conclut pas."""
        if self.european.shift is None or self.american.shift is None:
            return None
        return _MATCHES.get((self.european.shift, self.american.shift))

    def lines(self) -> tuple[str, ...]:
        """Ce que le programme affiche, et rien d'autre : des comptes de semaines et des décalages."""
        result = "non concluant" if self.matched is None else f"concorde avec {self.matched.label}"
        return (
            f"contrôle d'activité {ACTIVITY_VERSION} (nombre de ticks seulement, aucun prix)",
            f"semaines de référence : {self.reference_weeks} ; semaines d'écart : {self.gap_weeks} ; semaines "
            f"écartées (fêtes, partielles) : {self.excluded_weeks}",
            f"fenêtre européenne : {_window_text(self.european)}",
            f"fenêtre américaine : {_window_text(self.american)}",
            f"résultat : {result}",
        )


def _window_text(window: WindowResult) -> str:
    return f"décalage {_SHOWN_SHIFTS[window.shift]} ; semaines d'accord {window.agreeing}/{window.weeks}"


def read_ticks(path: Path) -> list[tuple[datetime, int]]:
    """Heure du serveur et nombre de ticks de chaque barre : aucune autre colonne n'est prise."""
    bars: list[tuple[datetime, int]] = []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            moment = server_time_text((row.get("datetime") or "").strip())
            ticks = (row.get("tick_volume") or "").strip()
            if moment is None or not ticks.isascii() or not ticks.isdigit():
                raise LabDataError("nombre de ticks illisible dans le fichier M15")
            bars.append((moment, int(ticks)))
    return bars


def _week_of(day: date) -> date:
    return day - timedelta(days=(day.weekday() + 1) % 7)


def _profiles(bars: Sequence[tuple[datetime, int]]) -> dict[date, Profile]:
    """Par semaine, médiane quart d'heure par quart d'heure de la part des ticks du jour, du lundi au vendredi."""
    days: dict[date, list[int]] = defaultdict(lambda: [0] * _QUARTERS)
    for moment, ticks in bars:
        if moment.weekday() < 5:
            days[moment.date()][moment.hour * 4 + moment.minute // 15] += ticks
    weeks: dict[date, list[Profile]] = defaultdict(list)
    for day, counts in days.items():
        total = sum(counts)
        if total:
            weeks[_week_of(day)].append([count / total for count in counts])
    return {sunday: _median_profile(profiles) for sunday, profiles in weeks.items()}


def _median_profile(profiles: Sequence[Profile]) -> Profile:
    return [statistics.median(column) for column in zip(*profiles, strict=True)]


def _best_shift(week: Profile, reference: Profile, window: tuple[time, time]) -> int | None:
    """Décalage (heure observée moins heure de référence) qui corrèle le mieux, avec assez d'avance sur le suivant."""
    first, last = window[0].hour * 4, window[1].hour * 4
    scores: dict[int, float] = {}
    for shift in SHIFTS_HOURS:
        try:
            scores[shift] = statistics.correlation(week[first:last], reference[first - 4 * shift : last - 4 * shift])
        except statistics.StatisticsError:  # profil plat : corrélation incalculable
            return None
    best, second = sorted(scores, key=lambda shift: scores[shift], reverse=True)[:2]
    return best if scores[best] - scores[second] >= MIN_LEAD else None


def window_verdict(wins: Sequence[int | None]) -> WindowResult:
    """La fenêtre conclut si un même décalage gagne dans au moins quatre semaines retenues sur cinq."""
    counted = Counter(win for win in wins if win is not None)
    if not counted:
        return WindowResult(None, 0, len(wins))
    shift, agreeing = counted.most_common(1)[0]
    concluded = 5 * agreeing >= AGREEING_OUT_OF_FIVE * len(wins)
    return WindowResult(shift if concluded else None, agreeing, len(wins))


def activity(bars: Iterable[tuple[datetime, int]]) -> ActivityResult:
    """Contrôle sur les heures du serveur et les nombres de ticks. Une semaine est partielle quand le jeu commence après
    son lundi 00:00 ou finit avant le vendredi 22:45 ; la référence vient des semaines ordinaires (hors écart, hors
    fêtes), où les deux bases donnent la même heure."""
    ordered = sorted(bars)
    if not ordered:
        nothing = WindowResult(None, 0, 0)
        return ActivityResult(0, 0, 0, nothing, nothing)
    first_bar, last_bar = ordered[0][0], ordered[-1][0]
    profiles = _profiles(ordered)
    years = range(first_bar.year, last_bar.year + 1)
    gaps = {week.sunday: week for year in years for week in gap_weeks(year)}
    ordinary: list[Profile] = []
    retained: dict[date, Profile] = {}
    excluded = 0
    for sunday, profile in sorted(profiles.items()):
        complete = first_bar <= datetime.combine(sunday + timedelta(days=1), time(0)) and last_bar >= datetime.combine(
            sunday + timedelta(days=5), _EARLIEST_CLOSE
        )
        days = (sunday + timedelta(days=offset) for offset in range(7))
        if not complete or (sunday not in gaps and any((day.month, day.day) in _HOLIDAYS for day in days)):
            excluded += 1
        elif sunday in gaps:
            retained[sunday] = profile
        else:
            ordinary.append(profile)

    complete_years = {year for year in years if all(week.sunday in retained for week in gap_weeks(year))}
    enough = not count_faults([gaps[sunday] for sunday in retained], complete_years)
    if not (enough and ordinary):
        nothing = WindowResult(None, 0, len(retained))
        return ActivityResult(len(ordinary), len(retained), excluded, nothing, nothing)
    reference = _median_profile(ordinary)
    european, american = (
        window_verdict([_best_shift(week, reference, window) for week in retained.values()])
        for window in (EUROPEAN_WINDOW, AMERICAN_WINDOW)
    )
    return ActivityResult(len(ordinary), len(retained), excluded, european, american)
