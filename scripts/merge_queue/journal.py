"""Journal public de la file : un ticket GitHub, où chaque fait n'est écrit qu'une fois."""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from scripts.merge_queue.github_api import Hub


@dataclass(frozen=True, slots=True)
class Notice:
    """Une ligne du journal. ``memory`` identifie le fait : il ne sera pas réécrit pour la même liste."""

    line: str
    memory: str


class Journal:
    """Le dépôt est public : ni horaire de séance, ni contenu de la liste au-delà des numéros de PR."""

    def __init__(self, hub: Hub, owner: str, digest: str, may_write: Callable[[], bool]) -> None:
        self._hub = hub
        self._owner = owner
        self._digest = digest
        self._may_write = may_write
        self._texts: list[str] | None = None

    def _marker(self, memory: str) -> str:
        key = hashlib.sha256(f"{self._digest}|{memory}".encode()).hexdigest()[:20]
        return f"<!-- file-de-fusion {key} -->"

    def remembers(self, memory: str) -> bool:
        if self._texts is None:
            self._texts = list(self._hub.journal())
        marker = self._marker(memory)
        return any(marker in text for text in self._texts)

    def announce(self, notices: Sequence[Notice], *, mention: bool = True) -> None:
        """Écrit les seules lignes nouvelles, en un seul commentaire."""
        if not notices or not self._may_write():
            return
        new = [notice for notice in notices if not self.remembers(notice.memory)]
        if not new:
            return
        head = f"@{self._owner} " if mention else ""
        lines = [f"{head}File de fusion, liste `{self._digest[:12]}`", ""]
        lines += [f"- {notice.line}" for notice in new]
        lines += ["", *(self._marker(notice.memory) for notice in new)]
        text = "\n".join(lines)
        self._hub.write_journal(text)
        self._texts = [*(self._texts or []), text]
