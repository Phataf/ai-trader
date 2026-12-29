"""Le service XM tient ses deux verrous du poste pendant toute sa vie (ADR 0058, § 7, étapes 2 et 5 ; ADR 0055, § B3).

- ``ServiceReadings`` : le verrou des lectures, ``read_lock``. Aucune autre lecture MetaTrader 5 dans cette session
  Windows.
- ``DesignatedTerminal`` : **ce** terminal, réservé par son dossier dans toutes les sessions du poste, puis constaté
  ouvert et seul. Un refus ne garde rien, et rien n'a encore été demandé au terminal.

**Le nom du second verrou vient du dossier réel**, pas de son écriture : Windows donne à chaque dossier un numéro propre
au disque. Ni majuscules, ni raccourci, ni changement de nom ne trompent. Une copie du dossier est un autre terminal. Le
nom ne montre aucun chemin.

**Seul le fil principal prend ces verrous.** Sous Windows, un verrou appartient au fil qui l'a pris : pris par un fil
qui finit, il se perdrait alors que le service vit encore.

**Aucune sortie n'en dépend.** Seul le démarrage les prend ; la boucle ne les connaît pas, et rien ne les relit. Un
programme figé garde tout : il faut le fermer. Tué, Windows rend tout aussitôt.

Le programme de démarrage rend les lectures, puis le terminal en dernier. « Seul » se constate au démarrage : un
second terminal ouvert ensuite ne se voit pas ici. Hypothèses : H-TERMINAL-LOCK-GLOBAL et H-TERMINAL-FOLDER-ID
(``docs/runbook/xm-facts.md``).
"""

from __future__ import annotations

import hashlib
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Final

from . import read_lock
from .host import LocalMachine
from .read_lock import READ_LOCK_HELD, READ_LOCK_UNAVAILABLE, HeldReadLock, Kernel, ReadLockRefusedError

TERMINAL_LOCK_PREFIX: Final = "Global\\TraderIA-MT5-Terminal-"
TERMINAL: Final = "terminal"  # ce que dit le journal du verrou

TERMINAL_RESERVED: Final = "TERMINAL_RESERVED"
TERMINAL_LOCK_UNAVAILABLE: Final = "TERMINAL_LOCK_UNAVAILABLE"
TERMINAL_FOLDER_UNREADABLE: Final = "TERMINAL_FOLDER_UNREADABLE"
TERMINAL_NOT_RUNNING: Final = "TERMINAL_NOT_RUNNING"
TERMINAL_NOT_ALONE: Final = "TERMINAL_NOT_ALONE"
TERMINAL_NOT_UNIQUE: Final = "TERMINAL_NOT_UNIQUE"

_REASONS: Final[Mapping[str, str]] = {
    READ_LOCK_HELD: TERMINAL_RESERVED,
    READ_LOCK_UNAVAILABLE: TERMINAL_LOCK_UNAVAILABLE,
}


class TerminalRefusedError(Exception):
    """Le service ne prend pas ce terminal ; ``reason`` est l'un des six motifs de ce module, jamais un chemin."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def terminal_lock_name(program: Path) -> str:
    """Le nom du verrou de ce terminal. ``program`` : son ``terminal64.exe``. Un lien vers ce programme est suivi
    d'abord ; son dossier est celui du vrai programme."""
    try:
        folder = program.resolve(strict=True).parent.stat()
    except (OSError, ValueError):
        raise TerminalRefusedError(TERMINAL_FOLDER_UNREADABLE) from None  # l'erreur d'origine cite le chemin
    if not folder.st_ino:  # un disque sans numéro de dossier : deux terminaux y auraient le même nom
        raise TerminalRefusedError(TERMINAL_FOLDER_UNREADABLE)
    return TERMINAL_LOCK_PREFIX + hashlib.sha256(f"{folder.st_dev}:{folder.st_ino}".encode()).hexdigest()


def require_open_and_alone(machine: LocalMachine, program: Path) -> None:
    """Le terminal désigné tourne une seule fois, et aucun autre ne tourne. Rien n'est demandé au terminal : la liste
    des programmes du poste suffit. Un terminal dont le dossier ne se lit pas est un autre terminal."""
    designated = terminal_lock_name(program)
    running = machine.terminal_processes()
    mine = [one for one in running if _is(designated, Path(one.image))]
    if not mine:
        raise TerminalRefusedError(TERMINAL_NOT_RUNNING)
    if len(mine) > 1:
        raise TerminalRefusedError(TERMINAL_NOT_UNIQUE)
    if len(running) > 1:
        raise TerminalRefusedError(TERMINAL_NOT_ALONE)


def _is(designated: str, image: Path) -> bool:
    try:
        return terminal_lock_name(image) == designated
    except TerminalRefusedError:
        return False


def _require_main_thread() -> None:
    if threading.current_thread() is not threading.main_thread():
        raise RuntimeError("les verrous du service se prennent dans le fil principal")


class ServiceReadings:
    """Le verrou des lectures, tenu toute la vie du service. ``take`` lève ``ReadLockRefusedError``."""

    def __init__(self, *, kernel: Callable[[], Kernel | None] = read_lock.system_kernel) -> None:
        self._kernel = kernel
        self._held: HeldReadLock | None = None

    def take(self) -> None:
        _require_main_thread()
        self._held = read_lock.acquire(read_lock.READ_LOCK_NAME, self._kernel())

    def give_back(self) -> None:
        """Sans effet si rien n'est tenu."""
        held, self._held = self._held, None
        if held is not None:
            read_lock.release(held)


class DesignatedTerminal:
    """Le terminal du compte, réservé puis constaté ouvert et seul. ``take`` lève ``TerminalRefusedError``, ou
    ``HostUnreadableError`` si les programmes du poste ne se lisent pas ; elle ne garde alors rien."""

    def __init__(
        self,
        program: Path,
        *,
        machine: LocalMachine,
        kernel: Callable[[], Kernel | None] = read_lock.system_kernel,
    ) -> None:
        self._program = program
        self._machine = machine
        self._kernel = kernel
        self._held: HeldReadLock | None = None

    def take(self) -> None:
        _require_main_thread()
        name = terminal_lock_name(self._program)
        try:
            self._held = read_lock.acquire(name, self._kernel(), lock=TERMINAL)
        except ReadLockRefusedError as refused:
            raise TerminalRefusedError(_REASONS[refused.reason]) from None
        proven = False
        try:
            require_open_and_alone(self._machine, self._program)
            proven = True
        finally:
            if not proven:
                self.give_back()

    def give_back(self) -> None:
        """Sans effet si rien n'est tenu."""
        held, self._held = self._held, None
        if held is not None:
            read_lock.release(held)


__all__ = [
    "TERMINAL",
    "TERMINAL_FOLDER_UNREADABLE",
    "TERMINAL_LOCK_PREFIX",
    "TERMINAL_LOCK_UNAVAILABLE",
    "TERMINAL_NOT_ALONE",
    "TERMINAL_NOT_RUNNING",
    "TERMINAL_NOT_UNIQUE",
    "TERMINAL_RESERVED",
    "DesignatedTerminal",
    "ServiceReadings",
    "TerminalRefusedError",
    "require_open_and_alone",
    "terminal_lock_name",
]
