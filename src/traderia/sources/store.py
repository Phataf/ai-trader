"""Quarantaine en ajout seul, avec la règle de visibilité du laboratoire (option C).

Un contenu est visible à ``t`` si et seulement s'il était enregistré à ``t`` (``recorded_at <= t``) et disponible à
``t`` (``available_at <= t``). Une révision ne remplace jamais : elle succède, et un lecteur placé à ``t`` voit la
dernière révision visible à ``t`` de chaque chaîne.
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


class QuarantineStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: list[StoredItem] = []
        self._by_id: dict[UUID, StoredItem] = {}
        self._latest_by_ref: dict[tuple[str, str], StoredItem] = {}
        self._hashes: set[tuple[str, str]] = set()

    def put(self, item: SourceItem, recorded_at: datetime) -> StoredItem:
        with self._lock:
            if item.item_id in self._by_id:
                raise ValueError("contenu déjà enregistré")
            if recorded_at < item.fetched_at:
                raise ValueError("un contenu n'est pas enregistré avant sa collecte")
            chain_id = item.item_id
            if item.supersedes is not None:
                previous = self._by_id.get(item.supersedes)
                if previous is None or previous.item.source_id != item.source_id:
                    raise ValueError("la révision précédente est inconnue")
                if previous.item.revision + 1 != item.revision:
                    raise ValueError("les révisions se suivent")
                chain_id = previous.chain_id
            row = StoredItem(item, recorded_at, chain_id)
            self._rows.append(row)
            self._by_id[item.item_id] = row
            self._hashes.add((item.source_id, item.content_sha256))
            if item.external_ref is not None:
                self._latest_by_ref[(item.source_id, item.external_ref)] = row
            return row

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
