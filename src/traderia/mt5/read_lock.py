"""Verrou exclusif nommé des lectures MT5 (conception v1.1) : une seule lecture à la fois par session Windows.

Le processus Python qui parle au terminal le prend, et lui seul : le lanceur d'observation, la lecture D12, puis
HISTO-XM. La boucle d'observation est couverte par son lanceur. Il est pris avant tout geste sur le terminal ou le
disque (seule l'analyse des arguments le précède) et rendu en dernier, après la fermeture, dans tous les cas.

- Nom : ``READ_LOCK_NAME``, un seul par session Windows, dans l'espace de la session (``Local\\``). Aucun paramètre
  ni variable d'environnement ne le change ; seuls les tests le remplacent, par un nom propre.
- Portée : une session Windows. Deux sessions distinctes (autre utilisateur, bureau à distance) ont chacune leur espace
  ``Local\\`` : le verrou n'exclut pas une lecture dans l'une pendant une lecture dans l'autre, et rien ne le détecte.
- Primitive : ``CreateMutexW`` sans attributs de sécurité (poignée non héritée) ni propriétaire initial, puis
  ``WaitForSingleObject(h, 0)``. Libre : pris. Abandonné : pris, avec une ligne WARNING ``read_lock_abandoned``,
  qui ne constate rien sur le détenteur (un détenteur mort dont l'objet survit par une autre poignée ; si l'objet a
  été détruit, la prise suivante le recrée, sans marque). Tenu ailleurs : poignée fermée, ``READ_LOCK_HELD``. Tout
  autre cas (échec, nom pris par un autre type d'objet, accès refusé, session 0 ou illisible, hors Windows) :
  ``READ_LOCK_UNAVAILABLE``.
- Le mutex Windows est récursif : ce processus garde les noms qu'il tient, et refuse une seconde prise du même nom
  (``READ_LOCK_HELD``). Deux noms différents se tiennent ensemble.
- H-LOCK-SESSION (``docs/runbook/xm-facts.md``) : les lectures tournent dans une session interactive ; un service
  (session 0) ne partagerait pas le nom ``Local\\`` avec la session du propriétaire, d'où le refus.

Le service XM tient ce verrou toute sa vie, avec un second qui réserve son terminal (``terminal_hold``).
"""

from __future__ import annotations

import ctypes
import functools
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Final, Protocol

import structlog

READ_LOCK_NAME: Final = "Local\\TraderIA-MT5-Read"
READ_LOCK_HELD: Final = "READ_LOCK_HELD"
READ_LOCK_UNAVAILABLE: Final = "READ_LOCK_UNAVAILABLE"
READINGS: Final = "readings"  # ce que dit le journal : lequel des verrous, jamais son nom

WAIT_OBJECT_0: Final = 0x00000000
WAIT_ABANDONED: Final = 0x00000080
WAIT_TIMEOUT: Final = 0x00000102
WAIT_FAILED: Final = 0xFFFFFFFF

_log = structlog.get_logger(__name__)


class ReadLockRefusedError(Exception):
    """Le verrou n'est pas pris ; ``reason`` vaut ``READ_LOCK_HELD`` ou ``READ_LOCK_UNAVAILABLE``."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class Kernel(Protocol):
    """Les cinq gestes du noyau dont le verrou a besoin ; les tests en fournissent un faux."""

    def session_id(self) -> int | None: ...

    def create(self, name: str) -> int | None: ...

    def wait(self, handle: int) -> int: ...

    def release(self, handle: int) -> bool: ...

    def close(self, handle: int) -> None: ...


@dataclass(frozen=True)
class HeldReadLock:
    """Un verrou pris ; ``release`` le rend. ``lock`` : lequel, pour le journal."""

    kernel: Kernel
    handle: int
    name: str
    lock: str


@dataclass
class _ProcessState:
    holding: set[str] = field(default_factory=set)


_STATE: Final = _ProcessState()


if sys.platform == "win32":

    class _WindowsKernel:
        """``kernel32`` par ctypes, sur une instance propre : les signatures posées ici ne touchent aucun autre code."""

        def __init__(self) -> None:
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetCurrentProcessId.restype = ctypes.c_uint32
            k32.GetCurrentProcessId.argtypes = []
            k32.ProcessIdToSessionId.restype = ctypes.c_int
            k32.ProcessIdToSessionId.argtypes = [ctypes.c_uint32, ctypes.POINTER(ctypes.c_uint32)]
            k32.CreateMutexW.restype = ctypes.c_void_p
            k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
            k32.WaitForSingleObject.restype = ctypes.c_uint32
            k32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            k32.ReleaseMutex.restype = ctypes.c_int
            k32.ReleaseMutex.argtypes = [ctypes.c_void_p]
            k32.CloseHandle.restype = ctypes.c_int
            k32.CloseHandle.argtypes = [ctypes.c_void_p]
            self._k32 = k32

        def session_id(self) -> int | None:
            session = ctypes.c_uint32()
            if not self._k32.ProcessIdToSessionId(self._k32.GetCurrentProcessId(), ctypes.byref(session)):
                return None
            return int(session.value)

        def create(self, name: str) -> int | None:
            handle = self._k32.CreateMutexW(None, 0, name)  # aucun attribut : poignée non héritée ; aucun propriétaire
            return int(handle) if handle else None

        def wait(self, handle: int) -> int:
            return int(self._k32.WaitForSingleObject(handle, 0))

        def release(self, handle: int) -> bool:
            return bool(self._k32.ReleaseMutex(handle))

        def close(self, handle: int) -> None:
            self._k32.CloseHandle(handle)

    @functools.cache
    def _windows_kernel() -> _WindowsKernel:
        return _WindowsKernel()


def system_kernel() -> Kernel | None:
    """Le noyau Windows ; ``None`` ailleurs, ce qui refuse toute lecture."""
    if sys.platform == "win32":
        return _windows_kernel()
    return None


def _kernel() -> Kernel | None:
    return system_kernel()


def acquire(name: str, kernel: Kernel | None, *, lock: str = READINGS) -> HeldReadLock:
    """Prend le verrou ``name`` sans attendre, ou lève ``ReadLockRefusedError``."""
    if name in _STATE.holding:
        raise ReadLockRefusedError(READ_LOCK_HELD)
    if kernel is None:
        raise ReadLockRefusedError(READ_LOCK_UNAVAILABLE)
    session = kernel.session_id()
    if session is None or session == 0:
        raise ReadLockRefusedError(READ_LOCK_UNAVAILABLE)
    handle = kernel.create(name)
    if handle is None:
        raise ReadLockRefusedError(READ_LOCK_UNAVAILABLE)
    outcome = kernel.wait(handle)
    if outcome not in {WAIT_OBJECT_0, WAIT_ABANDONED}:
        kernel.close(handle)
        raise ReadLockRefusedError(READ_LOCK_HELD if outcome == WAIT_TIMEOUT else READ_LOCK_UNAVAILABLE)
    _STATE.holding.add(name)
    if outcome == WAIT_ABANDONED:
        _log.warning("read_lock_abandoned", lock=lock)
    return HeldReadLock(kernel, handle, name, lock)


def release(taken: HeldReadLock) -> None:
    """Rend le verrou : ``ReleaseMutex`` puis ``CloseHandle``. Un échec est journalisé, jamais levé : il masquerait
    l'exception de la lecture ; la poignée est fermée et le nom oublié dans tous les cas."""
    try:
        if not taken.kernel.release(taken.handle):
            _log.warning("read_lock_release_failed", lock=taken.lock)
    finally:
        taken.kernel.close(taken.handle)
        _STATE.holding.discard(taken.name)


@contextmanager
def held() -> Iterator[None]:
    """Le verrou de production le temps du bloc ; rendu à la sortie, même sur exception."""
    taken = acquire(READ_LOCK_NAME, _kernel())
    try:
        yield
    finally:
        release(taken)
