"""Entrées du Market Intelligence Engine : demandes et ports de lecture, propres à l'agent.

Les contenus externes et le laboratoire passent par les ports du noyau (``SourceReadPort``, ``LabReadPort``). Les ports
ci-dessous couvrent le reste. Ils sont branchés par la racine de composition, hors de l'agent : l'agent n'importe ni les
sources, ni la collecte, ni le connecteur. Ils sont en lecture seule, arrêtés à ``instant``.

Un port qui ne peut pas prouver sa lecture lève ``IntelligenceReadError`` ; il ne rend jamais une liste vide à la place.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal, Protocol
from uuid import UUID

from traderia.core.contracts.enums import DataOrigin
from traderia.core.contracts.financial import EconomicEvent
from traderia.core.contracts.market import Bar, Timeframe
from traderia.core.contracts.sources import SourceItem

from .observations import DatedRecord, SeriesEquivalence

_NAME = re.compile(r"[a-z0-9][a-z0-9_.\-]{1,50}")  # plus court qu'un Slug : des suffixes s'y ajoutent


class IntelligenceReadError(RuntimeError):
    """Lecture impossible ou incomplète : devient une lacune déclarée. Le message ne cite aucun contenu."""


@dataclass(frozen=True, slots=True)
class ObservationRead:
    records: tuple[DatedRecord, ...]
    withheld: int = 0  # contenus retenus faute de droits : comptés, jamais cités


class ObservationReadPort(Protocol):
    def observations(self, instant: datetime, series: str) -> ObservationRead:
        """Enregistrements normalisés d'une série, tirés de contenus visibles à ``instant`` dont les droits couvrent
        ``TRANSFORMATION`` et les usages de décision."""
        ...


@dataclass(frozen=True, slots=True)
class CalendarCoverage:
    """Période et région qu'un calendrier déclare avoir couvertes. Sans elle, l'absence d'événement ne dit rien."""

    region: str
    start: datetime
    end: datetime
    read_at: datetime  # instant où cette couverture était connue
    source_id: str
    data_origin: DataOrigin

    def __post_init__(self) -> None:
        if not self.start < self.end:
            raise ValueError("couverture vide ou inversée")


@dataclass(frozen=True, slots=True)
class CalendarRead:
    coverage: tuple[CalendarCoverage, ...]
    events: tuple[EconomicEvent, ...]
    withheld: int = 0  # événements retenus faute de droits : la couverture n'est alors plus prouvée


class CalendarReadPort(Protocol):
    def calendar(self, instant: datetime, start: datetime, end: datetime, regions: frozenset[str]) -> CalendarRead: ...


class BarReadPort(Protocol):
    def bars(self, instant: datetime, symbol: str, timeframe: Timeframe, count: int) -> Sequence[Bar]: ...


class StoryGrouper(Protocol):
    """Regroupe les dépêches qui racontent la même chose (``sources.dedup`` au branchement)."""

    def __call__(self, items: Sequence[SourceItem]) -> Sequence[Sequence[UUID]]: ...


@dataclass(frozen=True, slots=True)
class SeriesRequest:
    """Une grandeur voulue. ``series`` nomme une série, ou plusieurs si leur équivalence est déclarée et relue."""

    name: str
    series: tuple[str, ...]
    kind: Literal["MACRO", "FUNDAMENTAL", "SENTIMENT"] = "MACRO"
    currency: str | None = None
    max_age: timedelta | None = None  # par défaut : valeurs prudentes H-FRESH-01, à mesurer source par source
    equivalence: SeriesEquivalence | None = None

    def __post_init__(self) -> None:
        if not _NAME.fullmatch(self.name):
            raise ValueError("nom de grandeur invalide")
        if not self.series or len(set(self.series)) != len(self.series):
            raise ValueError("au moins une série, sans répétition")
        if len(self.series) > 1 and self.equivalence is None:
            raise ValueError("plusieurs séries exigent une équivalence déclarée")
        if self.equivalence is not None and set(self.series) != set(self.equivalence.producers):
            raise ValueError("l'équivalence couvre exactement les séries demandées")


@dataclass(frozen=True, slots=True)
class BarRequest:
    symbol: str
    timeframe: Timeframe
    count: int = 100
    max_age: timedelta = timedelta(hours=1)  # âge toléré de la dernière clôture

    def __post_init__(self) -> None:
        if self.count < 2 or self.max_age <= timedelta(0):
            raise ValueError("au moins deux barres et un âge positif")


@dataclass(frozen=True, slots=True)
class SnapshotRequest:
    """Ce que le décideur veut savoir à ``instant``. Tout ce qui est demandé et absent devient une lacune."""

    instant: datetime
    context_origin: DataOrigin  # provenance du contexte (marché lu), portée même sans aucun fait
    series: tuple[SeriesRequest, ...] = ()
    bars: tuple[BarRequest, ...] = ()
    regions: frozenset[str] = frozenset()
    calendar_horizon: timedelta = timedelta(hours=24)
    calendar_max_age: timedelta = timedelta(hours=12)
    news_window: timedelta | None = None  # None : actualités non demandées
    regimes: bool = True

    def __post_init__(self) -> None:
        if self.instant.tzinfo is None:
            raise ValueError("instant à fuseau explicite")
        if self.calendar_horizon <= timedelta(0) or self.calendar_max_age <= timedelta(0):
            raise ValueError("durées du calendrier positives")
        if self.news_window is not None and self.news_window <= timedelta(0):
            raise ValueError("fenêtre d'actualité positive")
        names = [s.name for s in self.series]
        if len(set(names)) != len(names):
            raise ValueError("deux grandeurs de même nom")
