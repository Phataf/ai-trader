"""Règle H1 : preuve, par les barres M15 du jeu lui-même, que le serveur suit « New York + 7 h » (fiche HISTO-XM v2.1,
§ 5 ; relecture du chantier 6, K1 à K4 ; complément sur la semaine partielle en bord de jeu). Fonctions pures, sur
les heures du serveur telles que le CSV les porte, avant toute conversion.

- **Semaines d'écart** : les États-Unis ont changé d'heure et pas encore l'Europe, du 2e au dernier dimanche de mars
  et du dernier dimanche d'octobre au 1er dimanche de novembre. Les dates se calculent par la règle (K4), jamais par
  une liste. Une semaine va du dimanche 00:00 au samedi, heure du serveur.
- Sous New York + 7 h, le marché ouvre chaque lundi à 00:00, heure du serveur, et aucune barre ne tombe le dimanche.
  Sous l'heure d'Europe de l'Est ou UTC+2 fixe, une semaine d'écart ouvre le dimanche vers 23:00.
- Une semaine d'écart complète est **concordante** si elle n'a aucune barre le dimanche et si sa première barre tombe
  le lundi entre 00:00 et 00:59 (K2) ; sinon c'est une **faute**. Une semaine d'écart partielle n'est jamais
  concordante ; seule une barre le dimanche y est une faute.
- **Ouverture vérifiée** : toute autre semaine complète, hors semaines du 25/12 et du 1/1, ouvre le lundi entre 00:00
  et 00:59 ; une semaine complète sans barre est une faute.
- **Plancher** (K3) : au moins quatre semaines concordantes, dont une d'automne, et deux par année civile dont toutes
  les semaines d'écart sont complètes.
- Une seule faute, ou une heure illisible, donne « non prouvé » : une valeur inconnue n'est jamais une preuve.

**H-IMPORT-04** (hypothèse non vérifiée, ``docs/runbook/xm-facts.md``) : la clôture du vendredi est la barre M15 de
23:45, heure du serveur. La semaine qui contient la dernière barre du jeu n'est complète que si cette barre tombe à
23:45 ou après. Une erreur sur cette hypothèse retire une semaine de la preuve ; elle n'en forge jamais une.

La preuve 2 (seconde mesure D12 dans une semaine d'écart) n'est pas codée : elle demandera une nouvelle version du
manifeste.
"""

from __future__ import annotations

import csv
import re
from collections import defaultdict
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import MAXYEAR, MINYEAR, UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Final, Literal
from zoneinfo import ZoneInfo

from ..catalog import LabDataError
from ..mt5_csv import TimeBasis

H1_RULE_VERSION: Final = "1.0.0"
PROOF_PREFIX: Final = f"Base horaire prouvée (H1, preuve 1, règle {H1_RULE_VERSION}) : "
REFUSAL_PREFIX: Final = "base horaire non prouvée (H1)"
FRIDAY_CLOSE: Final = time(23, 45)  # H-IMPORT-04
MIN_CONCORDANT: Final = 4
MIN_PER_COMPLETE_YEAR: Final = 2
_NEW_YORK: Final = ZoneInfo("America/New_York")

Season = Literal["SPRING", "AUTUMN"]


@dataclass(frozen=True, order=True)
class GapWeek:
    """Semaine d'écart, nommée par son dimanche (heure du serveur)."""

    sunday: date
    season: Season


@dataclass(frozen=True)
class H1Fault:
    week: date | None
    reason: str


@dataclass(frozen=True)
class H1Result:
    faults: tuple[H1Fault, ...]
    concordant: tuple[GapWeek, ...]
    open_checked_weeks: int
    concordant_by_year: tuple[tuple[int, int], ...] = field(default=())

    @property
    def proved(self) -> bool:
        return not self.faults

    def sentence(self, *, offset_seconds: int, measured_at: str) -> str:
        """Phrase des notes du descripteur, quand la preuve est acquise."""
        weeks = ", ".join(f"{week.sunday.isoformat()} ({_SEASON_FR[week.season]})" for week in self.concordant)
        by_year = ", ".join(f"{year} : {count}" for year, count in self.concordant_by_year)
        return (
            f"{PROOF_PREFIX}{len(self.concordant)} semaines d'écart concordantes, sans barre le dimanche et "
            f"ouvertes le lundi entre 00:00 et 00:59 ({weeks}) ; par année : {by_year} ; ouverture du lundi "
            f"vérifiée sur {self.open_checked_weeks} semaines complètes ; écart attendu à la date de la mesure "
            f"({measured_at}) "
            f"{offset_seconds} s, égal à l'écart mesuré."
        )

    def refusal(self) -> str:
        """Message du refus : première faute et nombre total de fautes."""
        if not self.faults:
            raise ValueError("aucune faute : rien à refuser")
        first = self.faults[0]
        where = f"semaine du {first.week.isoformat()}, " if first.week is not None else ""
        return f"{REFUSAL_PREFIX} : {where}{first.reason} ; {len(self.faults)} fautes au total"


_SEASON_FR: Final[dict[Season, str]] = {"SPRING": "printemps", "AUTUMN": "automne"}


def _sundays(year: int, month: int) -> list[date]:
    day = date(year, month, 1)
    day += timedelta(days=(6 - day.weekday()) % 7)
    sundays = []
    while day.month == month:
        sundays.append(day)
        day += timedelta(days=7)
    return sundays


def us_switches(year: int) -> tuple[date, date]:
    """Bascules américaines : 2e dimanche de mars, 1er dimanche de novembre."""
    return _sundays(year, 3)[1], _sundays(year, 11)[0]


def eu_switches(year: int) -> tuple[date, date]:
    """Bascules européennes : dernier dimanche de mars, dernier dimanche d'octobre."""
    return _sundays(year, 3)[-1], _sundays(year, 10)[-1]


def gap_weeks(year: int) -> tuple[GapWeek, ...]:
    us_spring, us_autumn = us_switches(year)
    eu_spring, eu_autumn = eu_switches(year)
    spans: tuple[tuple[date, date, Season], ...] = ((us_spring, eu_spring, "SPRING"), (eu_autumn, us_autumn, "AUTUMN"))
    weeks: list[GapWeek] = []
    for start, end, season in spans:
        sunday = start
        while sunday < end:
            weeks.append(GapWeek(sunday, season))
            sunday += timedelta(days=7)
    return tuple(weeks)


def measurement_excluded(at: datetime) -> bool:
    """Fenêtre d'exclusion des mesures (K1) : du vendredi qui précède chaque bascule au lundi qui la suit, bornes
    comprises. Les jours se lisent en UTC, l'heure de ``server_offset_measured_at`` : du vendredi 00:00:00Z au lundi
    23:59:59Z."""
    if at.tzinfo is None:
        raise ValueError("instant de mesure sans fuseau")
    day = at.astimezone(UTC).date()
    switches = (*us_switches(day.year), *eu_switches(day.year))
    return any(sunday - timedelta(days=2) <= day <= sunday + timedelta(days=1) for sunday in switches)


def expected_offset_seconds(basis: TimeBasis, at: datetime) -> int:
    """Écart heure du serveur moins UTC que donne la base déclarée à l'instant ``at``."""
    if basis.kind == "UTC":
        return 0
    offset = at.astimezone(_NEW_YORK).utcoffset()
    if offset is None:  # pragma: no cover - zoneinfo donne toujours un écart
        raise ValueError("écart de New York inconnu")
    return int(offset.total_seconds()) + basis.offset_hours * 3600


def _week_of(moment: datetime) -> date:
    return moment.date() - timedelta(days=(moment.weekday() + 1) % 7)


def _gap_index(first: date, last: date) -> dict[date, GapWeek]:
    return {week.sunday: week for year in range(first.year, last.year + 1) for week in gap_weeks(year)}


def _holiday_week(sunday: date) -> bool:
    days = {sunday + timedelta(days=offset) for offset in range(7)}
    return any((day.month, day.day) in ((12, 25), (1, 1)) for day in days)


def _opens_on_monday(first: datetime | None, sunday: date) -> bool:
    return first is not None and first.date() == sunday + timedelta(days=1) and first.hour == 0


def count_faults(concordant: Sequence[GapWeek], complete_years: Collection[int]) -> list[H1Fault]:
    """Plancher (K3) : quatre semaines concordantes au moins, dont une d'automne ; deux par année entièrement
    couverte."""
    faults: list[H1Fault] = []
    if len(concordant) < MIN_CONCORDANT:
        faults.append(H1Fault(None, f"semaines d'écart concordantes : {len(concordant)} ({MIN_CONCORDANT} exigées)"))
    elif not any(week.season == "AUTUMN" for week in concordant):
        faults.append(H1Fault(None, "aucune semaine d'écart concordante d'automne"))
    for year in sorted(complete_years):
        count = sum(1 for week in concordant if week.sunday.year == year)
        if count < MIN_PER_COMPLETE_YEAR:
            faults.append(
                H1Fault(None, f"semaines d'écart concordantes en {year} : {count} ({MIN_PER_COMPLETE_YEAR} exigées)")
            )
    return faults


def prove(times: Iterable[datetime | None]) -> H1Result:
    """Preuve 1 sur les heures d'ouverture des barres M15, à l'heure du serveur ; ``None`` marque une heure
    illisible."""
    readable: list[datetime] = []
    unreadable = 0
    for moment in times:
        if moment is None:
            unreadable += 1
        else:
            readable.append(moment)
    readable.sort()
    faults: list[H1Fault] = []
    if unreadable:
        faults.append(H1Fault(None, f"{unreadable} heure(s) illisible(s) dans le fichier M15"))
    if not readable:
        faults.append(H1Fault(None, "aucune barre M15 lisible"))
        return H1Result(faults=tuple(faults), concordant=(), open_checked_weeks=0)

    scan = _scan_weeks(readable)
    faults += scan.week_faults
    faults += count_faults(scan.concordant, scan.complete_years)
    by_year = tuple(
        (year, sum(1 for week in scan.concordant if week.sunday.year == year))
        for year in sorted({week.sunday.year for week in scan.concordant})
    )
    return H1Result(
        faults=tuple(faults),
        concordant=tuple(scan.concordant),
        open_checked_weeks=scan.open_checked,
        concordant_by_year=by_year,
    )


@dataclass
class _Scan:
    week_faults: list[H1Fault] = field(default_factory=list)
    concordant: list[GapWeek] = field(default_factory=list)
    open_checked: int = 0
    complete_years: set[int] = field(default_factory=set)


def _scan_weeks(readable: list[datetime]) -> _Scan:
    """Parcourt chaque semaine de la première à la dernière barre (heures triées), y compris les semaines sans barre."""
    first_bar, last_bar = readable[0], readable[-1]
    by_week: dict[date, list[datetime]] = defaultdict(list)
    for moment in readable:
        by_week[_week_of(moment)].append(moment)
    first_week, last_week = _week_of(first_bar), _week_of(last_bar)
    gaps = _gap_index(first_week, last_week + timedelta(days=6))
    scan = _Scan()
    incomplete_gap_years: set[int] = set()
    sunday = first_week
    while sunday <= last_week:
        bars = by_week.get(sunday, [])
        complete = first_bar <= datetime.combine(sunday + timedelta(days=1), time(0)) and last_bar >= datetime.combine(
            sunday + timedelta(days=5), FRIDAY_CLOSE
        )
        gap = gaps.get(sunday)
        if gap is not None:
            if not complete:
                incomplete_gap_years.add(sunday.year)
            _gap_week(scan, gap, bars, complete=complete)
        elif complete and not _holiday_week(sunday):
            scan.open_checked += 1
            if not _opens_on_monday(bars[0] if bars else None, sunday):
                scan.week_faults.append(H1Fault(sunday, _opening(bars[0] if bars else None)))
        sunday += timedelta(days=7)
    scan.complete_years = {
        year
        for year in range(first_week.year, last_week.year + 1)
        if year not in incomplete_gap_years and all(first_week <= week.sunday <= last_week for week in gap_weeks(year))
    }
    return scan


def _gap_week(scan: _Scan, gap: GapWeek, bars: list[datetime], *, complete: bool) -> None:
    """Semaine d'écart : une barre le dimanche est toujours une faute ; complète, elle est concordante (K2) ou fautive ;
    partielle, elle n'est jamais concordante."""
    sunday_bars = sum(1 for moment in bars if moment.date() == gap.sunday)
    first = bars[0] if bars else None
    if sunday_bars:
        scan.week_faults.append(H1Fault(gap.sunday, f"{sunday_bars} barre(s) le dimanche, première à {bars[0]:%H:%M}"))
    elif complete and _opens_on_monday(first, gap.sunday):
        scan.concordant.append(gap)
    elif complete:
        scan.week_faults.append(H1Fault(gap.sunday, _opening(first)))


_SERVER_TIME: Final = re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?")


def read_server_times(path: Path) -> list[datetime | None]:
    """Heures du serveur de la colonne ``datetime``, lues telles quelles, avant toute conversion, avec le même lecteur
    que ``read_mt5_bars_csv`` (``csv.DictReader``, UTF-8 avec ou sans BOM) ; ``None`` pour une heure illisible."""
    times: list[datetime | None] = []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            text = (row.get("datetime") or "").strip()
            times.append(_server_time(text))
    return times


def _server_time(text: str) -> datetime | None:
    """Heure au motif attendu et valide, sinon ``None`` : un 30 février, 24:00 ou une minute 60 sont illisibles.
    Une date de la première ou de la dernière année du calendrier est refusée : conversions et durées y débordent."""
    if not _SERVER_TIME.fullmatch(text):
        return None
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.year in (MINYEAR, MAXYEAR):
        raise LabDataError(f"date hors de portée dans le CSV : {text}")
    return moment


def _opening(first: datetime | None) -> str:
    if first is None:
        return "aucune barre dans la semaine"
    return f"ouverture le {_DAYS_FR[first.weekday()]} à {first:%H:%M} au lieu du lundi entre 00:00 et 00:59"


_DAYS_FR: Final = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
