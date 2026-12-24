"""Contrôles d'un jeu HISTO-XM avant son import (conception v1.2) : fonctions pures, sur le manifeste du collecteur et
les heures du serveur telles que le CSV les porte. Elles ne lisent aucun fichier et ne connaissent aucune provenance.

Ces contrôles disent l'état du jour de la lecture, jamais celui des barres passées : l'ouverture des semaines (C6) et la
règle H1 (``h1.py``) s'en chargent. Aucun paramètre ne contourne un contrôle.

| N° | Contrôle |
| --- | --- |
| C1 | la source de prix est ``<compte>-bid`` |
| C2 | ``first_bar`` et ``last_bar`` sont ceux du CSV ; chaque fenêtre d'appel dure de 0 à 120 s |
| C3 | l'appel tombe en séance normale du serveur |
| C4 | la barre la plus tardive est fermée à la fin de l'appel |
| C5 | la barre la plus tardive est récente au début de l'appel |
| C6 | au plus 10 % des semaines complètes n'ouvrent pas le lundi à 00:00 (H-IMPORT-05) |
| C7 | l'heure de cotation n'est pas postérieure à l'appel |

C2 à C5 jugent chaque fichier transmis, sur son propre appel. C6 porte sur M15 : il ne juge que l'ouverture des
semaines, et la note compte celles où un jour ouvré entier est sans barre, sans les refuser.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Final

from traderia.storage.market import TIMEFRAMES

from ..catalog import LabDataError
from ..mt5_csv import TimeBasis
from .h1 import (
    DECLARABLE,
    NEW_YORK_PLUS_7,
    ServerBase,
    expected_hours,
    expected_offset_seconds,
    is_complete,
)

TOLERANCE: Final = timedelta(seconds=60)
_TOLERANCE_MS: Final = 60_000
_LONGEST_WINDOW_MS: Final = 120_000
_STALEST: Final = timedelta(minutes=30)  # C5 : la dernière barre ouverte au plus 30 min avant l'appel
_SESSION_START: Final = time(0, 30)
_SESSION_END: Final = time(23, 45)
_FRIDAY_END: Final = time(20, 0)
_CLOSED_DAYS: Final = frozenset({(12, 24), (12, 25), (12, 31), (1, 1)})
_HOLIDAYS: Final = frozenset({(12, 25), (1, 1)})  # semaines hors C6, comme pour H1
_MAX_LATE_TENTHS: Final = 1  # C6 : une semaine sur dix au plus
_LISTED_WEEKS: Final = 10  # note de C6 : dates écrites, au-delà le nombre seul
_OUT_OF_RANGE: Final = (OverflowError, OSError, ValueError)  # horodatage que la plateforme ne sait pas lire
_WEEKDAYS: Final = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")


@dataclass(frozen=True)
class BarsFile:
    """Une entrée du manifeste et la colonne ``datetime`` de son CSV, texte lu tel quel."""

    timeframe: str
    first_bar: object
    last_bar: object
    window_ms: object
    times: Sequence[str]


def _refuse(code: str, reason: str) -> LabDataError:
    return LabDataError(f"contrôle d'import {code} : {reason}")


def _integer(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _window(value: object, where: str) -> tuple[int, int, bool]:
    """Bornes d'un appel en millisecondes UTC, dans l'ordre ; dit si elles étaient inversées (horloge du poste)."""
    bounds = [_integer(item) for item in value] if isinstance(value, (list, tuple)) else []
    if len(bounds) != 2 or bounds[0] is None or bounds[1] is None:
        raise _refuse("C2", f"{where} : deux instants entiers attendus")
    start, end = bounds[0], bounds[1]
    if start - end > _TOLERANCE_MS:
        raise _refuse("C2", f"{where} : fenêtre inversée de plus de 60 s")
    if end - start > _LONGEST_WINDOW_MS:
        raise _refuse("C2", f"{where} : fenêtre de plus de 120 s")
    return min(start, end), max(start, end), end < start


def _server(milliseconds: int, time_basis: TimeBasis) -> datetime:
    """Instant UTC du poste, lu à l'heure du serveur que donne la base déclarée à cette date."""
    try:
        moment = datetime.fromtimestamp(milliseconds / 1000, UTC)
        return moment.replace(tzinfo=None) + timedelta(seconds=expected_offset_seconds(time_basis, moment))
    except _OUT_OF_RANGE as error:
        raise _refuse("C2", "instant d'appel hors de portée") from error


def _times(file: BarsFile) -> list[datetime]:
    try:
        times = [datetime.fromisoformat(text) for text in file.times]
    except ValueError as error:
        raise _refuse("C2", f"{file.timeframe} : heure illisible dans le CSV") from error
    if any(moment.tzinfo is not None for moment in times):
        raise _refuse("C2", f"{file.timeframe} : heure du serveur avec un fuseau dans le CSV")
    return times


def _check_bounds(file: BarsFile) -> None:
    if not file.times or (file.first_bar, file.last_bar) != (file.times[0], file.times[-1]):
        raise _refuse("C2", f"{file.timeframe} : first_bar ou last_bar différent du CSV")


def in_normal_session(moment: datetime) -> bool:
    """Lundi à jeudi de 00:30 à 23:45, vendredi de 00:30 à 20:00, heure du serveur, hors 24, 25, 31/12 et 1/1."""
    if moment.weekday() > 4 or (moment.month, moment.day) in _CLOSED_DAYS:
        return False
    end = _FRIDAY_END if moment.weekday() == 4 else _SESSION_END
    return _SESSION_START <= moment.time() <= end


def _check_freshness(timeframe: str, latest: datetime, start: datetime, end: datetime) -> None:
    if not in_normal_session(start):
        raise _refuse(
            "C3", f"appel {timeframe} à {start:%Y-%m-%d %H:%M} (serveur) hors séance : fraîcheur non vérifiable"
        )
    if latest + TIMEFRAMES[timeframe] > end + TOLERANCE:
        raise _refuse("C4", f"dernière barre {timeframe} de {latest:%H:%M} non fermée à la fin de l'appel")
    if latest < start - _STALEST - TOLERANCE:
        raise _refuse(
            "C5", f"dernière barre {timeframe} du {latest:%Y-%m-%d %H:%M}, trop ancienne à la date de l'appel"
        )


def _complete_weeks(times: Sequence[datetime], base: ServerBase) -> list[tuple[date, datetime | None]]:
    """Semaines complètes du jeu au sens de la preuve 1 (semaines d'écart comprises), hors fêtes : dimanche et première
    barre."""
    by_week: dict[date, list[datetime]] = defaultdict(list)
    for moment in sorted(times):
        by_week[moment.date() - timedelta(days=(moment.weekday() + 1) % 7)].append(moment)
    first_bar, last_bar = min(times), max(times)
    weeks: list[tuple[date, datetime | None]] = []
    sunday = min(by_week)
    while sunday <= max(by_week):
        days = (sunday + timedelta(days=offset) for offset in range(7))
        if is_complete(base, sunday, first_bar, last_bar) and not any((d.month, d.day) in _HOLIDAYS for d in days):
            bars = by_week.get(sunday)
            weeks.append((sunday, bars[0] if bars else None))
        sunday += timedelta(days=7)
    return weeks


def _opening(first: datetime | None) -> str:
    return "aucune barre" if first is None else f"{_WEEKDAYS[first.weekday()]} {first:%H:%M}"


def _opens_on_time(base: ServerBase, sunday: date, first: datetime | None) -> bool:
    return first == expected_hours(base, sunday)[0]


def _missing_days(times: Sequence[datetime], weeks: Sequence[tuple[date, datetime | None]]) -> str:
    """Semaines complètes où un jour ouvré entier est sans barre : leur nombre et les premières dates."""
    traded = {moment.date() for moment in times}
    holed = [
        sunday for sunday, _ in weeks if any(sunday + timedelta(days=offset) not in traded for offset in range(1, 6))
    ]
    text = f"Semaines avec un jour ouvré entier sans barre : {len(holed)}"
    if holed:
        listed = ", ".join(sunday.isoformat() for sunday in holed[:_LISTED_WEEKS])
        more = len(holed) - _LISTED_WEEKS
        text += f" (dimanches {listed}{f' et {more} de plus' if more > 0 else ''})"
    return f"{text}."


def _check_weeks(times: Sequence[datetime], base: ServerBase) -> str:
    """C6 : rend la note, ou refuse avec de quoi décider sans ouvrir un prix."""
    weeks = _complete_weeks(times, base)
    opened = [_opens_on_time(base, sunday, first) for sunday, first in weeks]
    late = [sunday for (sunday, _), on_time in zip(weeks, opened, strict=True) if not on_time]
    saturdays = sum(1 for moment in times if moment.weekday() == 5)
    when = "le lundi à 00:00" if base == NEW_YORK_PLUS_7 else "à l'heure attendue"
    count = f"{len(late)} semaine(s) sur {len(weeks)} n'ouvrent pas {when}"
    if 10 * len(late) > _MAX_LATE_TENTHS * len(weeks):
        totals = Counter(sunday.year for sunday, _ in weeks)
        late_by_year = Counter(sunday.year for sunday in late)
        by_year = ", ".join(f"{year} : {late_by_year[year]} sur {totals[year]}" for year in sorted(totals))
        openings = Counter(_opening(first) for _, first in weeks)
        by_opening = ", ".join(f"{opening} : {number}" for opening, number in sorted(openings.items()))
        raise _refuse(
            "C6",
            f"{count} (10 % au plus) ; par année : {by_year} ; par ouverture : {by_opening} ; semaines décalées : "
            f"{', '.join(day.isoformat() for day in late)} ; barres M15 le samedi : {saturdays}",
        )
    longest = run = 0
    for on_time in opened:
        run = 0 if on_time else run + 1
        longest = max(longest, run)
    return (
        f"C6, sur M15, ne juge que l'ouverture de la semaine : {count} ; plus longue suite : {longest} ; barres M15 le "
        f"samedi : {saturdays}. {_missing_days(times, weeks)}"
    )


def _check_quote(value: object, start: datetime, end: datetime) -> str:
    """C7 : la cotation ne peut pas venir de l'avenir ; son ancienneté n'est jamais un refus (H-HISTO-05)."""
    if value is None:
        return "C7 : heure de cotation non mesurée."
    seconds = _integer(value)
    if seconds is None:
        raise _refuse("C7", "heure de cotation : secondes entières du serveur ou null attendus")
    try:
        quote = datetime.fromtimestamp(seconds, UTC).replace(tzinfo=None)  # échelle du serveur, jamais une heure UTC
    except _OUT_OF_RANGE as error:
        raise _refuse("C7", "heure de cotation hors de portée") from error
    if quote > end + TOLERANCE:
        raise _refuse("C7", "heure de cotation postérieure à l'appel")
    if quote >= start - TOLERANCE:
        return "C7 : heure de cotation dans la fenêtre de l'appel (indice favorable)."
    return "C7 : heure de cotation antérieure à l'appel (non concluant)."


def check_import(
    *,
    account_ref: str,
    price_source: str,
    time_basis: TimeBasis,
    files: Sequence[BarsFile],
    quote_time_server: object,
    quote_window_ms: object,
) -> tuple[str, ...]:
    """Rend les phrases des notes, ou refuse l'import au premier contrôle en défaut. ``files`` porte l'entrée M15 et
    celle de l'unité importée si elle diffère : C3 à C5 jugent chacune, C6 la M15."""
    if price_source != f"{account_ref}-bid":
        raise _refuse("C1", f"source de prix refusée : {account_ref}-bid attendue")
    inverted = False
    calls: list[tuple[BarsFile, datetime, datetime]] = []
    for file in files:
        _check_bounds(file)
        start_ms, end_ms, swapped = _window(file.window_ms, file.timeframe)
        calls.append((file, _server(start_ms, time_basis), _server(end_ms, time_basis)))
        inverted = inverted or swapped
    quote_start_ms, quote_end_ms, swapped = _window(quote_window_ms, "cotation")
    quote_call = (_server(quote_start_ms, time_basis), _server(quote_end_ms, time_basis))
    inverted = inverted or swapped

    m15_times: list[datetime] = []
    units = " et ".join(file.timeframe for file in files)
    notes = [f"Contrôles d'import C1 à C7 passés : appel en séance, dernière barre fermée et récente, sur {units}."]
    if inverted:
        notes.append("Fenêtre d'appel inversée de 60 s au plus, remise dans l'ordre.")
    try:  # une date du CSV au bord du calendrier (an 1, an 9999) fait déborder les durées
        for file, start, end in calls:
            times = _times(file)
            _check_freshness(file.timeframe, max(times), start, end)
            if file.timeframe == "M15":
                m15_times = times
        if not m15_times:
            raise _refuse("C2", "aucune entrée M15")
        notes.append(_check_weeks(m15_times, DECLARABLE.get(time_basis, NEW_YORK_PLUS_7)))
    except OverflowError as error:
        raise _refuse("C2", "date du CSV hors de portée") from error
    notes.append(_check_quote(quote_time_server, *quote_call))
    return tuple(notes)
