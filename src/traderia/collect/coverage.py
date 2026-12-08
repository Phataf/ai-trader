"""Registre de couverture : les intervalles réellement LUS avec succès, par provenance, compte, symbole et flux.

Il distingue un trou de collecte (intervalle jamais lu : coupure, arrêt) d'un trou de la source (intervalle lu, sans
donnée). La reprise après une coupure part de la frontière de ce registre, jamais d'une supposition. Il vit sous la
racine marquée du magasin (``<racine>/_coverage/…``) et suit la même règle de provenance : il ne s'ouvre que sur un
magasin écrivable dont le type admet la provenance de la source.

Format : JSON Lines en ajout seul, une ligne par lecture enregistrée APRÈS l'écriture de ses données (une lecture
écrite mais non enregistrée est simplement relue : l'écriture est idempotente). Une dernière ligne tronquée par un
arrêt brutal est ignorée.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from traderia.core.contracts import DataOrigin
from traderia.observability.logging import get_logger
from traderia.storage.market import ALLOWED_ORIGINS, MarketStore, MarketStoreEnvironmentError, path_segment

from .settings import Stream

_log = get_logger(__name__)


@dataclass(frozen=True, slots=True, order=True)
class Window:
    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        if self.start.tzinfo is None or self.end.tzinfo is None:
            raise ValueError("intervalle sans fuseau")
        if self.end <= self.start:
            raise ValueError("intervalle vide ou inversé")


def merge(windows: list[Window]) -> list[Window]:
    merged: list[Window] = []
    for window in sorted(windows):
        if merged and window.start <= merged[-1].end:
            last = merged[-1]
            merged[-1] = Window(last.start, max(last.end, window.end))
        else:
            merged.append(window)
    return merged


def subtract(span: Window, covered: list[Window]) -> list[Window]:
    """Parties de ``span`` absentes de ``covered`` (fusionnés)."""
    gaps, cursor = [], span.start
    for window in covered:
        if window.end <= cursor or window.start >= span.end:
            continue
        if window.start > cursor:
            gaps.append(Window(cursor, window.start))
        cursor = max(cursor, window.end)
    if cursor < span.end:
        gaps.append(Window(cursor, span.end))
    return gaps


class CoverageLedger:
    def __init__(self, store: MarketStore, origin: DataOrigin) -> None:
        if store.kind is None:
            raise MarketStoreEnvironmentError("registre de couverture : magasin écrivable (racine marquée) exigé")
        if origin not in ALLOWED_ORIGINS[store.kind]:
            raise MarketStoreEnvironmentError(f"registre : provenance {origin.value} refusée ({store.kind.value})")
        self._store, self._origin = store, origin

    def _path(self, account_ref: str, symbol: str, stream: Stream) -> Path:
        return self._store.root.joinpath(
            "_coverage",
            f"origin={path_segment(self._origin.value)}",
            f"account={path_segment(account_ref)}",
            f"symbol={path_segment(symbol)}",
            f"{path_segment(stream)}.jsonl",
        )

    def record(
        self, account_ref: str, symbol: str, stream: Stream, window: Window, *, rows: int, read_at: datetime
    ) -> None:
        path = self._path(account_ref, symbol, stream)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(
            {
                "start": window.start.isoformat(),
                "end": window.end.isoformat(),
                "rows": rows,
                "read_at": read_at.isoformat(),
            },
            sort_keys=True,
        )
        with path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def windows(self, account_ref: str, symbol: str, stream: Stream) -> list[Window]:
        path = self._path(account_ref, symbol, stream)
        if not path.exists():
            return []
        found = []
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            try:
                data = json.loads(line)
                found.append(Window(datetime.fromisoformat(data["start"]), datetime.fromisoformat(data["end"])))
            except (ValueError, KeyError, TypeError):
                _log.warning("coverage_line_ignored", stream=stream, symbol=symbol, line=number)
        return merge(found)

    def frontier(self, account_ref: str, symbol: str, stream: Stream) -> datetime | None:
        """Fin de la lecture la plus récente : la relève suivante reprend là (moins le recouvrement)."""
        windows = self.windows(account_ref, symbol, stream)
        return windows[-1].end if windows else None

    def uncovered(self, account_ref: str, symbol: str, stream: Stream, span: Window) -> list[Window]:
        return subtract(span, self.windows(account_ref, symbol, stream))
