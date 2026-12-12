"""Gestionnaire de sources : droits, budgets, secours, révisions et quarantaine.

Pour une collecte d'un type donné, le gestionnaire essaie la source demandée puis ses secours déclarés pour ce type,
dans l'ordre et sans boucle. Chaque étape est tracée. Une source est passée (et le secours essayé) si elle n'est pas
active, si elle est payante sans autorisation, si son droit de collecte n'est pas établi, si son budget refuse, ou si
elle échoue. Un contenu reçu devient un ``SourceItem`` en quarantaine : même référence et même contenu, il est ignoré ;
même référence et contenu différent, il devient une révision qui succède à la précédente, jamais un écrasement.

Une réponse est enregistrée en entier ou pas du tout. Si un autre collecteur a écrit entre la relecture et l'écriture,
la réponse déjà reçue est repréparée une fois après relecture des chaînes, sans nouvel appel à la source ; un second
conflit arrête la collecte. Une quarantaine injoignable remonte à l'appelant : ce n'est pas une panne de la source.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Literal

from traderia.core.contracts.enums import DataOrigin
from traderia.core.contracts.sources import AvailabilityBasis, SourceDescriptor, SourceItem, SourceKind
from traderia.core.ids import uuid7
from traderia.core.ports import Clock

from .adapter import FetchRequest, RawItem, SourceAdapter, SourceError, SourceMalformedError, safe_external_ref
from .budget import SourceBudget
from .rights import RightsPolicy
from .store import QuarantineConflictError, QuarantineUnavailableError, QuarantineWriter, holds_nul

AttemptOutcome = Literal["OK", "SKIPPED", "FAILED"]


@dataclass(frozen=True, slots=True)
class SourceSettings:
    paid_sources_allowed: bool = False  # aucun budget payant autorisé par le propriétaire au 2026-12-07
    max_items_per_fetch: int = 500


@dataclass(frozen=True, slots=True)
class CollectAttempt:
    source_id: str
    outcome: AttemptOutcome
    reason: str = ""  # code stable, jamais de contenu reçu ni de secret


@dataclass(frozen=True, slots=True)
class CollectOutcome:
    kind: SourceKind
    requested_at: datetime  # instant interrogé, enregistré tel quel
    source_used: str | None
    stored: tuple[SourceItem, ...] = ()
    duplicates: int = 0
    attempts: tuple[CollectAttempt, ...] = field(default_factory=tuple)

    @property
    def ok(self) -> bool:
        return self.source_used is not None


class SourceConfigurationError(ValueError):
    pass


class SourceManager:
    def __init__(
        self,
        *,
        adapters: Sequence[SourceAdapter],
        clock: Clock,
        budget: SourceBudget,
        store: QuarantineWriter,
        settings: SourceSettings | None = None,
        on_attempt: Callable[[CollectAttempt], None] | None = None,
    ) -> None:
        self._adapters: dict[str, SourceAdapter] = {}
        for adapter in adapters:
            source_id = adapter.descriptor.source_id
            if source_id in self._adapters:
                raise SourceConfigurationError(f"source déclarée deux fois : {source_id}")
            self._adapters[source_id] = adapter
        for adapter in adapters:
            for fallback in adapter.descriptor.fallbacks:
                if fallback.source_id not in self._adapters:
                    raise SourceConfigurationError(f"secours inconnu : {fallback.source_id}")
        self._clock = clock
        self._budget = budget
        self._store = store
        self._settings = settings or SourceSettings()
        self._on_attempt = on_attempt
        refusal = budget.subscriptions_allowed([a.descriptor for a in adapters])
        if refusal is not None:
            raise SourceConfigurationError(
                f"source payante refusée au démarrage ({refusal.reason}) : {refusal.source_id}"
            )

    @property
    def descriptors(self) -> Mapping[str, SourceDescriptor]:
        return {k: a.descriptor for k, a in self._adapters.items()}

    def rights_policy(self) -> RightsPolicy:
        """Contrôle d'usage sur les droits à la collecte et les droits actuels des descripteurs déclarés."""
        return RightsPolicy(self.descriptors)

    def chain(self, source_id: str, kind: SourceKind) -> tuple[str, ...]:
        """La source demandée puis ses secours successifs pour ce type, sans boucle."""
        order: list[str] = []
        current: str | None = source_id
        while current is not None and current not in order:
            order.append(current)
            adapter = self._adapters.get(current)
            current = None if adapter is None else adapter.descriptor.fallback_for(kind)
        return tuple(order)

    def collect(self, source_id: str, kind: SourceKind, *, since: datetime | None = None) -> CollectOutcome:
        requested_at = self._clock.now()
        attempts: list[CollectAttempt] = []
        for candidate in self.chain(source_id, kind):
            adapter = self._adapters.get(candidate)
            skip = self._skip_reason(adapter, kind)
            if skip is not None or adapter is None:
                attempts.append(self._trace(CollectAttempt(candidate, "SKIPPED", skip or "UNKNOWN_SOURCE")))
                continue
            refusal = self._budget.reserve(adapter.descriptor, requested_at)
            if refusal is not None:
                attempts.append(self._trace(CollectAttempt(candidate, "SKIPPED", refusal.reason)))
                continue
            try:
                raws = adapter.fetch(FetchRequest(kind=kind, requested_at=requested_at, since=since))
                if len(raws) > self._settings.max_items_per_fetch:
                    raise SourceMalformedError("trop de contenus dans une réponse")
                stored, duplicates = self._quarantine_with_reread(adapter, kind, raws, requested_at)
            except SourceError as exc:
                attempts.append(self._trace(CollectAttempt(candidate, "FAILED", type(exc).__name__)))
                continue
            except QuarantineConflictError:  # un autre collecteur tient déjà ce contenu : pas de secours
                attempts.append(self._trace(CollectAttempt(candidate, "FAILED", "QUARANTINE_CONFLICT")))
                break
            except QuarantineUnavailableError:
                self._trace(CollectAttempt(candidate, "FAILED", "QUARANTINE_UNAVAILABLE"))
                raise
            except ValueError:  # contenu hors contrat : rien n'est stocké de cette réponse
                attempts.append(self._trace(CollectAttempt(candidate, "FAILED", "INVALID_ITEM")))
                continue
            attempts.append(self._trace(CollectAttempt(candidate, "OK")))
            return CollectOutcome(kind, requested_at, candidate, stored, duplicates, tuple(attempts))
        return CollectOutcome(kind, requested_at, None, attempts=tuple(attempts))

    def _skip_reason(self, adapter: SourceAdapter | None, kind: SourceKind) -> str | None:
        if adapter is None:
            return "UNKNOWN_SOURCE"
        d = adapter.descriptor
        checks = (
            (kind not in d.kinds, "KIND_NOT_PROVIDED"),
            (d.status != "ACTIVE", "NOT_ACTIVE"),
            (d.paid and not self._settings.paid_sources_allowed, "PAID_NOT_AUTHORIZED"),
            (not d.rights.automated_collection, "RIGHT_AUTOMATED_COLLECTION"),
            (not d.rights.storage, "RIGHT_STORAGE"),
        )
        return next((reason for failed, reason in checks if failed), None)

    def _quarantine_with_reread(
        self, adapter: SourceAdapter, kind: SourceKind, raws: Sequence[RawItem], fetched_at: datetime
    ) -> tuple[tuple[SourceItem, ...], int]:
        try:
            return self._quarantine(adapter, kind, raws, fetched_at)
        except QuarantineConflictError:
            return self._quarantine(adapter, kind, raws, fetched_at)  # relit chaque chaîne, sans nouvel appel réseau

    def _quarantine(
        self, adapter: SourceAdapter, kind: SourceKind, raws: Sequence[RawItem], fetched_at: datetime
    ) -> tuple[tuple[SourceItem, ...], int]:
        items: list[SourceItem] = []
        pending: dict[str, SourceItem] = {}  # dernière révision du lot, par référence externe
        hashes: set[str] = set()
        duplicates = 0
        for raw in raws:
            item = self._to_item(adapter, kind, raw, fetched_at=fetched_at, pending=pending, hashes=hashes)
            if item is None:
                duplicates += 1
                continue
            items.append(item)
            hashes.add(item.content_sha256)
            if item.external_ref is not None:
                pending[item.external_ref] = item
        if items:  # une seule écriture : tout ou rien
            self._store.put_batch(items, max(self._clock.now(), fetched_at))
        return tuple(items), duplicates

    def _to_item(
        self,
        adapter: SourceAdapter,
        kind: SourceKind,
        raw: RawItem,
        *,
        fetched_at: datetime,
        pending: Mapping[str, SourceItem],
        hashes: set[str],
    ) -> SourceItem | None:
        d = adapter.descriptor
        if holds_nul((raw.title, raw.body, raw.external_ref, raw.url, raw.language, *raw.symbols)):
            raise SourceMalformedError("un texte contient un caractère NUL")
        # le contrat retire les espaces autour des textes : l'empreinte et la référence se calculent sur la même forme
        title = None if raw.title is None else raw.title.strip()
        body = raw.body.strip()
        digest = SourceItem.digest(title, body)
        acquisition = adapter.acquisition
        origin = DataOrigin.SIMULATED if acquisition == "SIMULATED" else DataOrigin.EXTERNAL_HISTORICAL
        external_ref = None if raw.external_ref is None else safe_external_ref(raw.external_ref.strip())
        revision, supersedes = 1, None
        if external_ref is not None:
            previous = pending.get(external_ref) or self._store.latest_for(d.source_id, external_ref)
            if previous is not None:
                if previous.data_origin is not origin:  # avant tout enregistrement : pas de lot à moitié stocké
                    raise SourceMalformedError("une révision garde la provenance de la précédente")
                if previous.content_sha256 == digest:
                    return None
                revision, supersedes = previous.revision + 1, previous.item_id
        elif digest in hashes or self._store.contains(d.source_id, digest):
            return None
        basis: AvailabilityBasis
        if acquisition == "HISTORICAL_DOWNLOAD":
            if raw.claimed_available_at is None or raw.basis in {None, "OBSERVED_FETCH"}:
                raise SourceMalformedError("un historique déclare sa disponibilité et son fondement")
            basis, available_at = raw.basis or "PROVIDER_CLAIM", raw.claimed_available_at
        elif acquisition == "SIMULATED" and raw.claimed_available_at is not None:
            basis, available_at = raw.basis or "PROVIDER_CLAIM", raw.claimed_available_at
        else:
            basis, available_at = "OBSERVED_FETCH", fetched_at
        return SourceItem(
            item_id=uuid7(),
            source_id=d.source_id,
            kind=kind,
            data_origin=origin,
            acquisition=acquisition,
            fetched_at=fetched_at,
            published_at=raw.published_at,
            available_at=available_at,
            availability_basis=basis,
            revision=revision,
            supersedes=supersedes,
            vintage=raw.vintage,
            external_ref=external_ref,
            title=title,
            body=body,
            url=raw.url,
            symbols=raw.symbols,
            language=raw.language,
            content_sha256=digest,
            rights=d.rights,
        )

    def _trace(self, attempt: CollectAttempt) -> CollectAttempt:
        if self._on_attempt is not None:
            self._on_attempt(attempt)
        return attempt


def monthly_subscriptions_usd(descriptors: Sequence[SourceDescriptor]) -> Decimal:
    return sum((d.cost_monthly_usd for d in descriptors if d.status == "ACTIVE"), Decimal("0"))
