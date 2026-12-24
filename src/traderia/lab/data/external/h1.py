"""Règle H1 2.0.0 : preuve, par les barres M15 du jeu lui-même, de la base horaire du serveur (fiche HISTO-XM v2.1,
§ 5 ; décision 10 du propriétaire du 24/12, règle v4). Fonctions pures, sur les heures du serveur telles que le CSV les
porte, avant toute conversion.

- **Bases**, liste fermée : New York + 7 h et Europe de l'Est, seules déclarables ; UTC+2 et UTC+3, contre-hypothèses.
- **H-IMPORT-06** (hypothèse non vérifiée, ``docs/runbook/xm-facts.md``) : le marché ouvre le dimanche à 17:00 et ferme
  le vendredi à 17:00, heure de New York. Chaque base en donne l'ouverture et la clôture de la semaine, à l'heure du
  serveur. Une semaine va du dimanche 00:00 au samedi, heure du serveur.
- **Fautes** : toute barre avant l'ouverture attendue ou à partir de la clôture attendue, même en semaine partielle ou
  de fête ; une semaine complète, hors semaines du 25/12 et du 1/1 (les semaines d'écart comptent toujours), dont la
  première barre ne tombe pas dans l'heure qui suit l'ouverture, ou sans barre. Une clôture anticipée n'est pas une
  faute. Une semaine est complète si le jeu commence au plus tard à son ouverture et finit au plus tôt à sa dernière
  barre attendue (clôture moins 15 min).
- **Semaines d'écart** : les États-Unis ont changé d'heure et pas encore l'Europe, du 2e au dernier dimanche de mars et
  du dernier dimanche d'octobre au 1er dimanche de novembre. Les dates se calculent par la règle (K4), jamais par une
  liste. Une semaine d'écart complète et sans faute est **concordante**.
- **Plancher** (K3) : au moins quatre semaines concordantes, dont une d'automne, et deux par année civile dont toutes
  les semaines d'écart sont complètes.
- **Preuve** (``decide``) : la base déclarée n'a aucune faute, plancher compris, chaque autre base a au moins une
  semaine fautive, et une heure illisible refuse tout. Le contrôle d'activité (``h1_activity``) doit ensuite conclure
  pour la même base. Une valeur inconnue n'est jamais une preuve ; le refus donne le nombre de fautes de chaque base et
  n'en propose aucune.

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

H1_RULE_VERSION: Final = "2.0.0"
PROOF_PREFIX: Final = f"Base horaire prouvée (H1, preuve 1, règle {H1_RULE_VERSION}) : "
REFUSAL_PREFIX: Final = "base horaire non prouvée (H1)"
MIN_CONCORDANT: Final = 4
MIN_PER_COMPLETE_YEAR: Final = 2
_NEW_YORK: Final = ZoneInfo("America/New_York")
_EASTERN_EUROPE: Final = ZoneInfo("Europe/Athens")
_MARKET_EDGE: Final = time(17)  # H-IMPORT-06 : ouverture du dimanche et clôture du vendredi, à New York
_LAST_BAR: Final = timedelta(minutes=15)

Season = Literal["SPRING", "AUTUMN"]


@dataclass(frozen=True)
class ServerBase:
    """Heure qu'un serveur pourrait suivre, pour la preuve seulement."""

    key: str
    label: str

    def server_time(self, instant: datetime) -> datetime:
        """Instant avec fuseau, lu à l'heure de ce serveur, sans fuseau."""
        if self.key == "new-york-7":
            return instant.astimezone(_NEW_YORK).replace(tzinfo=None) + timedelta(hours=7)
        if self.key == "eastern-europe":
            return instant.astimezone(_EASTERN_EUROPE).replace(tzinfo=None)
        hours = {"utc+2": 2, "utc+3": 3}[self.key]
        return instant.astimezone(UTC).replace(tzinfo=None) + timedelta(hours=hours)


NEW_YORK_PLUS_7: Final = ServerBase("new-york-7", "New York + 7 h")
EASTERN_EUROPE: Final = ServerBase("eastern-europe", "Europe de l'Est")
UTC_PLUS_2: Final = ServerBase("utc+2", "UTC+2")
UTC_PLUS_3: Final = ServerBase("utc+3", "UTC+3")
BASES: Final = (NEW_YORK_PLUS_7, EASTERN_EUROPE, UTC_PLUS_2, UTC_PLUS_3)
DECLARABLE: Final[dict[TimeBasis, ServerBase]] = {
    TimeBasis("SERVER_NY_OFFSET", 7): NEW_YORK_PLUS_7,
    TimeBasis("SERVER_EASTERN_EUROPE"): EASTERN_EUROPE,
}


def expected_hours(base: ServerBase, sunday: date) -> tuple[datetime, datetime]:
    """Ouverture et clôture attendues de la semaine du ``sunday``, à l'heure du serveur (H-IMPORT-06)."""
    opening = datetime.combine(sunday, _MARKET_EDGE, tzinfo=_NEW_YORK)
    closing = datetime.combine(sunday + timedelta(days=5), _MARKET_EDGE, tzinfo=_NEW_YORK)
    return base.server_time(opening), base.server_time(closing)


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
    base: ServerBase = NEW_YORK_PLUS_7

    @property
    def proved(self) -> bool:
        return not self.faults

    def sentence(self, *, offset_seconds: int, measured_at: str) -> str:
        """Phrase des notes du descripteur, quand la preuve est acquise. La date de la mesure est déjà écrite par la
        phrase de D12, les heures d'ouverture découlent de la base et de la version de la règle."""
        weeks = ", ".join(f"{week.sunday.isoformat()} ({_SEASON_FR[week.season]})" for week in self.concordant)
        chosen = " Deuxième hypothèse, choisie après un refus." if self.base == EASTERN_EUROPE else ""
        return (
            f"{PROOF_PREFIX}{self.base.label} ; semaines d'écart concordantes : {weeks} ; {self.open_checked_weeks} "
            f"autres vérifiées ; {offset_seconds} s attendus et mesurés.{chosen} Déduit des barres, jamais mesuré."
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
    zone = _EASTERN_EUROPE if basis.kind == "SERVER_EASTERN_EUROPE" else _NEW_YORK
    offset = at.astimezone(zone).utcoffset()
    if offset is None:  # pragma: no cover - zoneinfo donne toujours un écart
        raise ValueError("écart du serveur inconnu")
    return int(offset.total_seconds()) + basis.offset_hours * 3600


def _week_of(moment: datetime) -> date:
    return moment.date() - timedelta(days=(moment.weekday() + 1) % 7)


def _gap_index(first: date, last: date) -> dict[date, GapWeek]:
    return {week.sunday: week for year in range(first.year, last.year + 1) for week in gap_weeks(year)}


def _holiday_week(sunday: date) -> bool:
    days = {sunday + timedelta(days=offset) for offset in range(7)}
    return any((day.month, day.day) in ((12, 25), (1, 1)) for day in days)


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


def judge(times: Iterable[datetime | None], base: ServerBase) -> H1Result:
    """Ouvertures, clôtures et plancher d'une base, sur les heures d'ouverture des barres M15 à l'heure du serveur ;
    ``None`` marque une heure illisible."""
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
        return H1Result(faults=tuple(faults), concordant=(), open_checked_weeks=0, base=base)

    scan = _scan_weeks(readable, base)
    faults += scan.week_faults
    faults += count_faults(scan.concordant, scan.complete_years)
    return H1Result(
        faults=tuple(faults),
        concordant=tuple(scan.concordant),
        open_checked_weeks=scan.open_checked,
        base=base,
    )


def prove(times: Iterable[datetime | None]) -> H1Result:
    """Ouvertures, clôtures et plancher de la base « New York + 7 h » ; la preuve d'un jeu passe par ``decide``."""
    return judge(times, NEW_YORK_PLUS_7)


@dataclass(frozen=True)
class H1Verdict:
    declared_result: H1Result
    refusal_reason: str | None


def decide(times: Sequence[datetime | None], declared: ServerBase) -> H1Verdict:
    """La base déclarée est retenue si elle n'a aucune faute et si chaque autre base a une semaine fautive."""
    results = {base: judge(times, base) for base in BASES}
    chosen = results[declared]
    others_clean = [
        base for base, result in results.items() if base != declared and all(f.week is None for f in result.faults)
    ]
    if any(fault.week is not None for fault in chosen.faults):
        reason = chosen.refusal()
    elif others_clean:
        reason = f"{REFUSAL_PREFIX} : plus d'une base sans semaine fautive, la preuve ne départage pas"
    elif chosen.faults:
        reason = chosen.refusal()
    else:
        return H1Verdict(chosen, None)
    counts = ", ".join(f"{base.label} : {len(results[base].faults)}" for base in BASES)
    return H1Verdict(chosen, f"{reason} ; fautes par base : {counts}")


@dataclass
class _Scan:
    week_faults: list[H1Fault] = field(default_factory=list)
    concordant: list[GapWeek] = field(default_factory=list)
    open_checked: int = 0
    complete_years: set[int] = field(default_factory=set)


def is_complete(base: ServerBase, sunday: date, first_bar: datetime, last_bar: datetime) -> bool:
    """Le jeu couvre la semaine entière : de son ouverture attendue à sa dernière barre attendue."""
    opening, closing = expected_hours(base, sunday)
    return first_bar <= opening and last_bar >= closing - _LAST_BAR


def _scan_weeks(readable: list[datetime], base: ServerBase) -> _Scan:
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
        complete = is_complete(base, sunday, first_bar, last_bar)
        gap = gaps.get(sunday)
        if gap is not None and not complete:
            incomplete_gap_years.add(sunday.year)
        opening, closing = expected_hours(base, sunday)
        fault = _outside_hours(bars, opening, closing)
        checked = complete and (gap is not None or not _holiday_week(sunday))
        first = bars[0] if bars else None
        if fault is None and checked and (first is None or first - opening >= timedelta(hours=1)):
            fault = _late_opening(first, opening)
        if fault is not None:
            scan.week_faults.append(H1Fault(sunday, fault))
        elif checked and gap is not None:
            scan.concordant.append(gap)
        if checked and gap is None:
            scan.open_checked += 1
        sunday += timedelta(days=7)
    scan.complete_years = {
        year
        for year in range(first_week.year, last_week.year + 1)
        if year not in incomplete_gap_years and all(first_week <= week.sunday <= last_week for week in gap_weeks(year))
    }
    return scan


def _outside_hours(bars: list[datetime], opening: datetime, closing: datetime) -> str | None:
    early = [moment for moment in bars if moment < opening]
    if early:
        return f"{len(early)} barre(s) avant l'ouverture attendue, première le {_day_time(early[0])}"
    late = [moment for moment in bars if moment >= closing]
    if late:
        return f"{len(late)} barre(s) après la clôture attendue, dernière le {_day_time(late[-1])}"
    return None


def _day_time(moment: datetime) -> str:
    return f"{_DAYS_FR[moment.weekday()]} à {moment:%H:%M}"


def _late_opening(first: datetime | None, opening: datetime) -> str:
    if first is None:
        return "aucune barre dans la semaine"
    return (
        f"ouverture le {_day_time(first)} au lieu du {_DAYS_FR[opening.weekday()]} entre {opening:%H}:00 et "
        f"{opening:%H}:59"
    )


_SERVER_TIME: Final = re.compile(r"\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(:\d{2})?")


def read_server_times(path: Path) -> list[datetime | None]:
    """Heures du serveur de la colonne ``datetime``, lues telles quelles, avant toute conversion, avec le même lecteur
    que ``read_mt5_bars_csv`` (``csv.DictReader``, UTF-8 avec ou sans BOM) ; ``None`` pour une heure illisible."""
    times: list[datetime | None] = []
    with path.open(newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            text = (row.get("datetime") or "").strip()
            times.append(server_time_text(text))
    return times


def server_time_text(text: str) -> datetime | None:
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


_DAYS_FR: Final = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
