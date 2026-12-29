"""Bancs de la réservation du terminal par le service (ADR 0058, § 7) : faux noyau à deux verrous, faux terminaux.

- ``TwoLockKernel`` distingue les deux verrous par leur nom et note chaque geste : l'ordre des prises et des rendus se
  lit dans ``calls``.
- Un « terminal » d'essai est un dossier avec un fichier ``terminal64.exe`` vide, et la liste des programmes du poste
  est donnée. Aucun terminal n'est cherché sur le poste.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from traderia.mt5 import read_lock
from traderia.mt5.host import TERMINAL_IMAGE, LocalMachine, ProcessIdentity
from traderia.mt5.read_lock import READINGS
from traderia.mt5.terminal_hold import TERMINAL, TERMINAL_LOCK_PREFIX


def kind_of(name: str) -> str:
    return TERMINAL if name.startswith(TERMINAL_LOCK_PREFIX) else READINGS


@dataclass
class TwoLockKernel:
    """Faux noyau : par défaut, les deux verrous sont libres. Chaque réponse se règle par verrou."""

    session: int | None = 1
    outcomes: dict[str, int] = field(default_factory=dict)
    without_handle: frozenset[str] = frozenset()
    calls: list[tuple[str, str]] = field(default_factory=list)
    names: list[str] = field(default_factory=list)

    def session_id(self) -> int | None:
        return self.session

    def create(self, name: str) -> int | None:
        kind = kind_of(name)
        self.calls.append(("create", kind))
        if kind in self.without_handle:
            return None
        self.names.append(name)
        return len(self.names)

    def wait(self, handle: int) -> int:
        return self.outcomes.get(self._kind(handle), read_lock.WAIT_OBJECT_0)

    def release(self, handle: int) -> bool:
        self.calls.append(("release", self._kind(handle)))
        return True

    def close(self, handle: int) -> None:
        self.calls.append(("close", self._kind(handle)))

    def _kind(self, handle: int) -> str:
        return kind_of(self.names[handle - 1])


def make_terminal(root: Path, name: str) -> Path:
    """Un faux terminal ; rend le chemin de son programme, comme la configuration d'un compte."""
    folder = root / name
    folder.mkdir()
    program = folder / TERMINAL_IMAGE
    program.touch()
    return program


def machine_running(*images: Path | str) -> LocalMachine:
    """Un poste où tournent ces programmes, et eux seuls."""
    named = tuple(str(image) for image in images)
    found = tuple(ProcessIdentity(image=image, pid=10 + rank, started=rank) for rank, image in enumerate(named))
    return LocalMachine(images=lambda: named, identities=lambda: found)
