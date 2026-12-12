"""Quarantaine en ajout seul, avec la règle de visibilité du laboratoire (option C).

Un contenu est visible à ``t`` si et seulement s'il était enregistré à ``t`` (``recorded_at <= t``) et disponible à
``t`` (``available_at <= t``). Une révision ne remplace jamais : elle succède, et un lecteur placé à ``t`` voit la
dernière révision visible à ``t`` de chaque chaîne.

Le magasin refuse (ADR 0038 § 2 et § 5) :
- un contenu sans droit de conservation ;
- une révision dont la précédente est inconnue (orpheline), d'une autre source, d'une autre référence externe, d'un
  autre type ou d'une autre provenance (une simulation ne masque jamais une donnée réelle), ou qui n'est pas la
  révision n-1 ;
- une branche : deux révisions qui succèdent au même contenu ;
- une seconde chaîne pour une référence externe qui en a déjà une.
La table persistante (migration 0011, numéro provisoire) appliquera les mêmes refus.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from traderia.core.contracts.sources import SourceItem, SourceKind


@dataclass(frozen=True, slots=True)
class StoredItem:
    item: SourceItem
    recorded_at: datetime
    chain_id: UUID  # identifiant de la première révision


class QuarantineRefusedError(ValueError):
    """Écriture refusée par la quarantaine : le motif ne cite jamais le contenu."""


class QuarantineStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: list[StoredItem] = []
        self._by_id: dict[UUID, StoredItem] = {}
        self._latest_by_ref: dict[tuple[str, str], StoredItem] = {}
        self._hashes: set[tuple[str, str]] = set()
        self._superseded: set[UUID] = set()

    def put(self, item: SourceItem, recorded_at: datetime) -> StoredItem:
        with self._lock:
            if item.item_id in self._by_id:
                raise QuarantineRefusedError("contenu déjà enregistré")
            if not item.rights.storage:
                raise QuarantineRefusedError("droit de conservation non établi")
            if recorded_at < item.fetched_at:
                raise QuarantineRefusedError("un contenu n'est pas enregistré avant sa collecte")
            chain_id = item.item_id
            if item.supersedes is not None:
                chain_id = self._check_succession(item, item.supersedes)
            elif item.external_ref is not None and (item.source_id, item.external_ref) in self._latest_by_ref:
                raise QuarantineRefusedError("cette référence a déjà une chaîne : un nouveau contenu lui succède")
            row = StoredItem(item, recorded_at, chain_id)
            self._rows.append(row)
            self._by_id[item.item_id] = row
            if item.supersedes is not None:
                self._superseded.add(item.supersedes)
            self._hashes.add((item.source_id, item.content_sha256))
            if item.external_ref is not None:
                self._latest_by_ref[(item.source_id, item.external_ref)] = row
            return row

    def _check_succession(self, item: SourceItem, supersedes: UUID) -> UUID:
        previous = self._by_id.get(supersedes)
        if previous is None:
            raise QuarantineRefusedError("la révision précédente est inconnue")
        p = previous.item
        if p.source_id != item.source_id or p.kind != item.kind:
            raise QuarantineRefusedError("une révision succède à un contenu de la même source et du même type")
        if item.external_ref is None or p.external_ref != item.external_ref:
            raise QuarantineRefusedError("une révision succède à un contenu de même référence externe")
        if p.data_origin is not item.data_origin:
            raise QuarantineRefusedError("une révision garde la provenance de la précédente")
        if p.revision + 1 != item.revision:
            raise QuarantineRefusedError("les révisions se suivent")
        if supersedes in self._superseded:
            raise QuarantineRefusedError("ce contenu a déjà une révision suivante : pas de branche")
        return previous.chain_id

    def latest_for(self, source_id: str, external_ref: str) -> SourceItem | None:
        with self._lock:
            row = self._latest_by_ref.get((source_id, external_ref))
            return None if row is None else row.item

    def contains(self, source_id: str, content_sha256: str) -> bool:
        with self._lock:
            return (source_id, content_sha256) in self._hashes

    def visible(
        self, instant: datetime, *, kind: SourceKind | None = None, source_id: str | None = None
    ) -> tuple[SourceItem, ...]:
        """Dernière révision de chaque chaîne visible à ``instant`` (``recorded_at <= t`` et ``available_at <= t``)."""
        with self._lock:
            rows = [
                r
                for r in self._rows
                if r.recorded_at <= instant
                and r.item.available_at <= instant
                and (kind is None or r.item.kind == kind)
                and (source_id is None or r.item.source_id == source_id)
            ]
        latest: dict[UUID, StoredItem] = {}
        for row in rows:
            current = latest.get(row.chain_id)
            if current is None or row.item.revision > current.item.revision:
                latest[row.chain_id] = row
        return tuple(sorted((r.item for r in latest.values()), key=lambda i: (i.available_at, str(i.item_id))))
