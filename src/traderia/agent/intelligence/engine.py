"""Market Intelligence Engine : ce que l'on savait à ``t``, avec quelle preuve, et ce qui manque (jalon 3.3).

Déterministe et sans modèle d'IA : mêmes entrées et même ``t``, même contenu (``replay_digest``). Il ne décide rien, ne
propose aucune taille et n'émet aucune intention. Un port indisponible donne une lacune et un fait manquant ; seule une
lecture trop proche du présent remonte à l'appelant, qui doit choisir un instant plus ancien.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Final
from uuid import UUID

from traderia.core.contracts.enums import DataOrigin
from traderia.core.contracts.intelligence import FactSubject, IntelligenceFact, IntelligenceSnapshot, KnowledgeRef
from traderia.core.contracts.sources import SourceItem, SourceKind
from traderia.core.ids import uuid7
from traderia.core.ports import (
    DECISION_USES,
    LabReadPort,
    LabReadUnavailableError,
    SourceReadPort,
    SourceReadUnavailableError,
)

from .facts import WITHHELD, absence, bar_facts, calendar_facts, news_facts, series_facts
from .identity import canonical_bytes, check_identities
from .observations import DatedRecord
from .ports import (
    BarReadPort,
    BarRequest,
    CalendarReadPort,
    IntelligenceReadError,
    ObservationReadPort,
    SeriesRequest,
    SnapshotRequest,
    StoryGrouper,
)

MAX_NEWS: Final = 500
MAX_GAPS: Final = 100  # limite du contrat
NEWS_KINDS: Final[tuple[SourceKind, ...]] = ("NEWS", "OFFICIAL")
_UNREADABLE: Final = "lecture indisponible"
_UNAVAILABLE: Final = (IntelligenceReadError, LabReadUnavailableError, SourceReadUnavailableError)


def _each_alone(items: Iterable[SourceItem]) -> tuple[tuple[UUID, ...], ...]:
    return tuple((i.item_id,) for i in items)


def replay_digest(snapshot: IntelligenceSnapshot) -> str:
    """Empreinte du contenu, sans ``snapshot_id`` (un ``uuid7`` par instantané) : égale entre deux rejeux au même
    instant sur les mêmes entrées."""
    content = snapshot.model_dump(mode="python", exclude={"snapshot_id"})
    return hashlib.sha256(canonical_bytes(content)).hexdigest()


class _Draft:
    def __init__(self, request: SnapshotRequest) -> None:
        self.request = request
        self.facts: list[IntelligenceFact] = []
        self.gaps: list[str] = []
        self.origins: set[DataOrigin] = {request.context_origin}
        self.regimes: tuple[UUID, ...] = ()
        self.knowledge: tuple[KnowledgeRef, ...] = ()

    def add(self, facts: Iterable[IntelligenceFact]) -> None:
        for fact in facts:
            self.facts.append(fact)
            self.origins.add(fact.data_origin)
            if fact.status in {"MISSING", "STALE", "CONFLICTING"}:
                self.gap(f"{fact.name} : {fact.reason}")

    def gap(self, text: str) -> None:
        shown = text[:500]
        if shown not in self.gaps:
            self.gaps.append(shown)

    def declared_gaps(self) -> tuple[str, ...]:
        ordered = sorted(self.gaps)
        if len(ordered) <= MAX_GAPS:
            return tuple(ordered)
        kept = ordered[: MAX_GAPS - 1]
        return (*kept, f"et {len(ordered) - len(kept)} autres lacunes")


@dataclass(frozen=True, slots=True)
class IntelligencePorts:
    """Ports branchés. Un port absent (``None``) vaut un port indisponible : lacune, jamais silence."""

    observations: ObservationReadPort | None = None
    calendar: CalendarReadPort | None = None
    bars: BarReadPort | None = None
    sources: SourceReadPort | None = None
    lab: LabReadPort | None = None
    stories: StoryGrouper | None = None


class MarketIntelligenceEngine:
    def __init__(self, ports: IntelligencePorts, *, new_id: Callable[[], UUID] = uuid7) -> None:
        self._ports = ports
        self._new_id = new_id

    def snapshot(self, request: SnapshotRequest) -> IntelligenceSnapshot:
        draft = _Draft(request)
        for series in request.series:
            self._series(draft, series)
        for bars in request.bars:
            self._bars(draft, bars)
        self._calendar(draft)
        self._news(draft)
        self._lab(draft)
        facts = sorted(check_identities(draft.facts), key=lambda f: (f.kind, f.name, str(f.fact_id)))
        return IntelligenceSnapshot(
            snapshot_id=self._new_id(),
            as_of=request.instant,
            facts=tuple(facts),
            regime_state_ids=draft.regimes,
            knowledge_refs=draft.knowledge,
            gaps=draft.declared_gaps(),
            input_origins=tuple(sorted(draft.origins)),
        )

    def _series(self, draft: _Draft, request: SeriesRequest) -> None:
        instant, origin = draft.request.instant, draft.request.context_origin
        subject = (
            FactSubject(scope="MARKET")
            if request.currency is None
            else FactSubject(scope="CURRENCY", currency=request.currency)
        )
        records: list[DatedRecord] = []
        withheld = 0
        try:
            if self._ports.observations is None:
                raise IntelligenceReadError("observations non branchées")
            for series in request.series:
                read = self._ports.observations.observations(instant, series)
                records.extend(read.records)
                withheld += read.withheld
        except _UNAVAILABLE:
            # une série lue sans l'autre ferait passer une vérification manquée pour un accord
            draft.add([absence(request.kind, subject, request.name, instant, reason=_UNREADABLE, origin=origin)])
            return
        if withheld:
            # rien ne date un contenu retenu : il peut être le plus récent, donc aucune valeur lue n'est affirmée
            draft.gap(f"{request.name} : {withheld} contenus retenus, droits non établis")
            draft.add([absence(request.kind, subject, request.name, instant, reason=WITHHELD, origin=origin)])
            return
        draft.add(series_facts(request, records, instant, origin))

    def _bars(self, draft: _Draft, request: BarRequest) -> None:
        instant, origin = draft.request.instant, draft.request.context_origin
        try:
            if self._ports.bars is None:
                raise IntelligenceReadError("barres non branchées")
            bars = self._ports.bars.bars(instant, request.symbol, request.timeframe, request.count)
        except _UNAVAILABLE:
            subject = FactSubject(scope="SYMBOL", symbol=request.symbol)
            name = f"bars-{request.timeframe.lower()}"
            draft.add([absence("TECHNICAL", subject, name, instant, reason=_UNREADABLE, origin=origin)])
            return
        draft.add(bar_facts(request, bars, instant, origin))

    def _calendar(self, draft: _Draft) -> None:
        request = draft.request
        if not request.regions:
            return
        end = request.instant + request.calendar_horizon
        try:
            if self._ports.calendar is None:
                raise IntelligenceReadError("calendrier non branché")
            read = self._ports.calendar.calendar(request.instant, request.instant, end, request.regions)
        except _UNAVAILABLE:
            market = FactSubject(scope="MARKET")
            for region in sorted(request.regions):
                name = f"calendar-coverage-{region.lower()}"
                why = "calendrier indisponible : aucun événement ne peut être exclu"
                draft.add([absence("EVENT", market, name, request.instant, reason=why, origin=request.context_origin)])
            return
        if read.withheld:
            # un événement retenu peut tomber n'importe quand : aucune période n'est prouvée sans lui
            draft.gap(f"calendrier : {read.withheld} événements retenus, droits non établis")
            read = replace(read, coverage=())
        for region in sorted(request.regions):
            draft.add(
                calendar_facts(
                    read,
                    region,
                    request.instant,
                    horizon=request.calendar_horizon,
                    max_age=request.calendar_max_age,
                    origin=request.context_origin,
                )
            )

    def _news(self, draft: _Draft) -> None:
        request = draft.request
        if request.news_window is None:
            return
        market = FactSubject(scope="MARKET")
        for kind in NEWS_KINDS:
            try:
                if self._ports.sources is None:
                    raise IntelligenceReadError("sources non branchées")
                read = self._ports.sources.visible_items(request.instant, uses=DECISION_USES, kind=kind)
            except _UNAVAILABLE:
                name = f"feed-{kind.lower()}"
                draft.add(
                    [
                        absence(
                            "NEWS",
                            market,
                            name,
                            request.instant,
                            reason=_UNREADABLE,
                            origin=request.context_origin,
                        )
                    ]
                )
                continue
            if read.withheld:
                draft.gap(f"{kind} : {len(read.withheld)} contenus retenus, droits non établis")
                name = f"feed-{kind.lower()}"
                draft.add(
                    [absence("NEWS", market, name, request.instant, reason=WITHHELD, origin=request.context_origin)]
                )
            recent = [
                i for i in read.items if request.instant - request.news_window < i.available_at <= request.instant
            ]
            recent.sort(key=lambda i: (i.available_at, str(i.item_id)))
            if len(recent) > MAX_NEWS:
                draft.gap(f"{kind} : {len(recent) - MAX_NEWS} dépêches plus anciennes non retenues")
                recent = recent[-MAX_NEWS:]
            stories = self._ports.stories(recent) if self._ports.stories is not None else _each_alone(recent)
            draft.add(news_facts(recent, stories, request.instant, request.news_window))

    def _lab(self, draft: _Draft) -> None:
        request = draft.request
        if not request.regimes:
            return
        try:
            if self._ports.lab is None:
                raise LabReadUnavailableError("laboratoire non branché")
            states = [
                (
                    bars,
                    self._ports.lab.regime_states(
                        request.instant, scope="SYMBOL", timeframe=bars.timeframe, symbol=bars.symbol
                    ),
                )
                for bars in request.bars
            ]
            knowledge = self._ports.lab.knowledge_as_of(request.instant)
        except _UNAVAILABLE:
            draft.gap("régimes et connaissances du laboratoire : lecture indisponible")
            return
        used = []
        for bars, found in states:
            if not found:
                draft.gap(f"régime de {bars.symbol} en {bars.timeframe} : aucun état publié par le laboratoire")
                continue
            newest = found[0]
            used.append(newest.state_id)
            draft.origins.add(newest.data_origin)
            if newest.status != "ESTIMATED":
                draft.gap(f"régime de {bars.symbol} en {bars.timeframe} : données insuffisantes")
            elif newest.validation != "VALIDATED":
                draft.gap(f"régime de {bars.symbol} en {bars.timeframe} : modèle expérimental, non validé")
        draft.regimes = tuple(used)
        draft.knowledge = tuple(
            KnowledgeRef(knowledge_id=k, revision=entry.revision) for k, entry in sorted(knowledge.items(), key=str)
        )
        for entry in knowledge.values():
            draft.origins.update(entry.data_origins)
