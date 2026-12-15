"""Bornes des cycles financiers (jalon 1.6, incrément 4 ; ADR 0020).

Le calendrier des cycles ne fait que dater : il ne ferme aucune position, ne change ni le risque, ni la fréquence, ni
l'exposition, et ne touche aucune fenêtre d'évaluation (règle absolue 12). La fin anticipée d'un cycle (objectif de
gain, limite de perte) relève du gestionnaire de cycles, pas de ce module.

- Bornes lues dans une configuration versionnée (``config/control/cycle_calendar.yaml``) : fuseau, premier jour de la
  semaine, minute de début de journée ; UTC, lundi et 00:00 par défaut, modifiables par le propriétaire.
- Hebdomadaire : de la borne du premier jour de la semaine à la suivante ; mensuel : du 1er au 1er ; personnalisé :
  ``length_days`` jours calendaires depuis le départ ; continu : une seule fenêtre sans fin programmée. Le premier
  cycle commence à son départ et s'achève à la borne suivante (première fenêtre partielle).
- Départ non fixé par le mandat : premier jour ouvré (lundi à vendredi dans le fuseau configuré) à la borne
  quotidienne, au plus tôt à la validité du mandat. C'est une hypothèse nommée (``H-CYC-FIRST-TRADING-DAY``) tant que
  les séances de cotation ne sont pas relevées (H-SYM-01).
- Identifiant de cycle : ``<type>-<AAAAMMJJ>``, date locale du début de la fenêtre ; il se reconstruit à l'identique.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from typing import Final, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

from traderia.config.loading import load_yaml_model
from traderia.core.contracts import FinancialCycle
from traderia.core.contracts.enums import CycleKind

FIRST_TRADING_DAY_HYPOTHESIS: Final = "H-CYC-FIRST-TRADING-DAY"
Weekday = Literal["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]
WEEKDAYS: Final[tuple[Weekday, ...]] = (
    "MONDAY",
    "TUESDAY",
    "WEDNESDAY",
    "THURSDAY",
    "FRIDAY",
    "SATURDAY",
    "SUNDAY",
)
SATURDAY: Final = 5


class CycleScheduleError(ValueError):
    """Bornes de cycle incalculables (instant sans fuseau, départ antérieur au mandat)."""


class CycleCalendar(BaseModel):
    """Calendrier versionné des bornes de cycle (``config/control/cycle_calendar.yaml``)."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    version: int = Field(default=1, ge=1)
    timezone: str = "UTC"
    week_starts_on: Weekday = "MONDAY"
    day_start_minute: int = Field(default=0, ge=0, le=1439)

    @field_validator("timezone")
    @classmethod
    def _known_zone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as error:
            raise ValueError(f"fuseau inconnu : {value}") from error
        return value

    @property
    def zone(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def boundary(self, day: date) -> datetime:
        """Début de la journée ``day`` dans le fuseau configuré, en UTC."""
        start = time(self.day_start_minute // 60, self.day_start_minute % 60)
        return datetime.combine(day, start, tzinfo=self.zone).astimezone(UTC)

    def local_day(self, instant: datetime) -> date:
        """Journée du calendrier qui contient ``instant`` (elle commence à la borne quotidienne)."""
        day = instant.astimezone(self.zone).date()
        return day if self.boundary(day) <= instant else day - timedelta(days=1)


def load_cycle_calendar(path: Path) -> CycleCalendar:
    """Calendrier des cycles ; une valeur invalide est refusée au chargement (``ConfigError``)."""
    return load_yaml_model(path, CycleCalendar)


@dataclass(frozen=True, slots=True)
class CycleWindow:
    cycle_id: str
    index: int  # rang du cycle depuis le premier (0)
    started_at: datetime
    scheduled_end: datetime | None  # None : cycle continu, aucune fin programmée


def require_utc(instant: datetime, what: str) -> datetime:
    if instant.tzinfo is None or instant.utcoffset() != timedelta(0):
        raise CycleScheduleError(f"{what} : instant en UTC à fuseau explicite attendu")
    return instant


def first_cycle_start(cycle: FinancialCycle, *, valid_from: datetime, calendar: CycleCalendar) -> datetime:
    require_utc(valid_from, "validité du mandat")
    if cycle.starts_at is not None:
        if cycle.starts_at < valid_from:
            raise CycleScheduleError("départ du cycle antérieur à la validité du mandat")
        return cycle.starts_at
    day = calendar.local_day(valid_from)  # hypothèse H-CYC-FIRST-TRADING-DAY
    if calendar.boundary(day) < valid_from:
        day += timedelta(days=1)
    while day.weekday() >= SATURDAY:
        day += timedelta(days=1)
    return calendar.boundary(day)


def _next_boundary(kind: CycleKind, after: datetime, calendar: CycleCalendar) -> datetime:
    """Première borne programmée strictement après ``after`` (hebdomadaire ou mensuelle)."""
    day = calendar.local_day(after)
    if kind is CycleKind.WEEKLY:
        target = WEEKDAYS.index(calendar.week_starts_on)
        day += timedelta(days=1)
        while day.weekday() != target:
            day += timedelta(days=1)
        return calendar.boundary(day)
    first_of_next = date(day.year + day.month // 12, day.month % 12 + 1, 1)
    return calendar.boundary(first_of_next)


def _custom_start(first_start: datetime, index: int, length_days: int, calendar: CycleCalendar) -> datetime:
    """Départ + ``index`` × ``length_days`` jours calendaires, à la même heure locale (changements d'heure compris)."""
    local = first_start.astimezone(calendar.zone).replace(tzinfo=None)
    return (local + timedelta(days=index * length_days)).replace(tzinfo=calendar.zone).astimezone(UTC)


def _window(kind: CycleKind, index: int, start: datetime, end: datetime | None, calendar: CycleCalendar) -> CycleWindow:
    return CycleWindow(
        cycle_id=f"{kind.value.lower()}-{calendar.local_day(start):%Y%m%d}",
        index=index,
        started_at=start,
        scheduled_end=end,
    )


def cycle_window(
    cycle: FinancialCycle, *, first_start: datetime, at: datetime, calendar: CycleCalendar
) -> CycleWindow | None:
    """Fenêtre programmée qui contient ``at`` ; ``None`` avant le départ du premier cycle."""
    require_utc(first_start, "départ du premier cycle")
    require_utc(at, "instant")
    if at < first_start:
        return None
    kind = cycle.kind
    if kind is CycleKind.CONTINUOUS:
        return _window(kind, 0, first_start, None, calendar)
    if kind is CycleKind.CUSTOM:
        length = cycle.length_days
        if length is None:  # garanti par le contrat FinancialCycle ; garde de typage
            raise CycleScheduleError("cycle personnalisé sans durée")
        index = max(0, (at - first_start).days // length - 1)
        while _custom_start(first_start, index + 1, length, calendar) <= at:
            index += 1
        start = _custom_start(first_start, index, length, calendar)
        return _window(kind, index, start, _custom_start(first_start, index + 1, length, calendar), calendar)
    index, start = 0, first_start
    end = _next_boundary(kind, start, calendar)
    while end <= at:
        index, start = index + 1, end
        end = _next_boundary(kind, start, calendar)
    return _window(kind, index, start, end, calendar)
