"""Ce que le poste dit hors du terminal, pour le mode observation du compte A (texte n° 2, approuvé avec 2-a).

Lecture seule, par la bibliothèque standard et l'API Windows (``ctypes``), sans commande externe ni dépendance :

- les serveurs internes de MetaTrader : une tentative de connexion TCP sur l'adresse locale, ports 22345 et 22346 ;
- les terminaux en marche : le chemin de l'image de chaque processus, ouvert pour une requête limitée seulement
  (``PROCESS_QUERY_LIMITED_INFORMATION``). Un processus qu'on ne peut pas ouvrir (système, autre compte, terminé entre
  temps) est omis. Si c'est le terminal observé, l'observation est refusée. Si c'en est un autre, il n'est pas vu :
  ni ``TERMINAL_NOT_ALONE`` (B et C), ni ``TERMINAL_NOT_UNIQUE`` ne le signalent. Le propriétaire vérifie donc
  lui-même les ``terminal64.exe`` en marche dans le Gestionnaire des tâches ;
- l'identité de chaque terminal : son PID et l'heure de démarrage du processus, par la même requête limitée. Un terminal
  fermé puis relancé au même chemin n'a plus la même identité (P0-3, V14) ;
- le dernier compte d'un terminal désigné : vrai, faux ou illisible, jamais une valeur (``last_account``).

Sauf pour ce dernier point, qui rend ``None``, toute autre réponse lève ``HostUnreadableError`` : une lecture en échec
n'est jamais prise pour « rien d'ouvert ». Le message ne cite ni adresse ni erreur d'origine.
"""

from __future__ import annotations

import ctypes
import errno
import socket
import sys
from collections.abc import Callable
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import PureWindowsPath
from typing import Any, Final

from .last_account import holds_account

INTERNAL_SERVER_PORTS: Final = (22345, 22346)
TERMINAL_IMAGE: Final = "terminal64.exe"
LOOPBACK: Final = "127.0.0.1"

_REFUSED: Final = frozenset({errno.ECONNREFUSED, 10061})  # 10061 : WSAECONNREFUSED
_QUERY_LIMITED: Final = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION : aucun autre droit
_MAX_PATH: Final = 32768


class HostUnreadableError(RuntimeError):
    """Le poste n'a pas pu être lu : jamais pris pour « rien d'ouvert »."""


def port_listening(port: int, *, timeout_seconds: float = 3.0) -> bool:
    """Vrai si un serveur écoute sur ``127.0.0.1:port`` ; faux s'il refuse la connexion ; sinon illisible.

    Le délai couvre les nouvelles tentatives de Windows avant le refus d'un port local fermé."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(timeout_seconds)
            code = probe.connect_ex((LOOPBACK, port))
    except OSError:
        code = None
    if code == 0:
        return True
    if code in _REFUSED:
        return False
    raise HostUnreadableError(f"port {port} : état illisible")


def _dll(name: str) -> Any:
    return ctypes.WinDLL(name, use_last_error=True)  # type: ignore[attr-defined,unused-ignore]


@dataclass(frozen=True, slots=True, kw_only=True)
class ProcessIdentity:
    """Une instance de processus : le chemin de son image, son PID et son heure de démarrage (FILETIME, en unités de
    100 ns). Le PID seul peut être réattribué ; avec l'heure de démarrage, il désigne une seule instance."""

    image: str
    pid: int
    started: int


def process_identities() -> tuple[ProcessIdentity, ...]:
    """Identité de chaque processus que le compte courant peut interroger."""
    if sys.platform != "win32":
        raise HostUnreadableError("processus : Windows seulement")
    kernel32 = _dll("kernel32")
    dword = wintypes.DWORD
    kernel32.K32EnumProcesses.argtypes = [ctypes.POINTER(dword), dword, ctypes.POINTER(dword)]
    kernel32.K32EnumProcesses.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes, kernel32.OpenProcess.restype = [dword, wintypes.BOOL, dword], wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, dword, wintypes.LPWSTR, ctypes.POINTER(dword)]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    times = ctypes.POINTER(wintypes.FILETIME)
    kernel32.GetProcessTimes.argtypes = [wintypes.HANDLE, times, times, times, times]
    kernel32.GetProcessTimes.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes, kernel32.CloseHandle.restype = [wintypes.HANDLE], wintypes.BOOL
    count = 1024
    while True:
        pids = (dword * count)()
        needed = dword()
        if not kernel32.K32EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(needed)):
            raise HostUnreadableError("processus : liste illisible")
        if needed.value < ctypes.sizeof(pids):
            break
        count *= 2
    found = []
    for pid in pids[: needed.value // ctypes.sizeof(dword)]:
        handle = kernel32.OpenProcess(_QUERY_LIMITED, False, pid)
        if not handle:
            continue
        try:
            buffer = ctypes.create_unicode_buffer(_MAX_PATH)
            size = dword(_MAX_PATH)
            created, ended, kernel, user = (wintypes.FILETIME() for _ in range(4))
            if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)) and kernel32.GetProcessTimes(
                handle, ctypes.byref(created), ctypes.byref(ended), ctypes.byref(kernel), ctypes.byref(user)
            ):
                started = (created.dwHighDateTime << 32) | created.dwLowDateTime
                found.append(ProcessIdentity(image=buffer.value, pid=int(pid), started=started))
        finally:
            kernel32.CloseHandle(handle)
    return tuple(found)


def process_images() -> tuple[str, ...]:
    """Chemin complet de l'image de chaque processus que le compte courant peut interroger."""
    return tuple(found.image for found in process_identities())


@dataclass(frozen=True, slots=True, kw_only=True)
class LocalMachine:
    """Le port ``Machine`` du mode observation, sur le poste lui-même. Les lectures sont injectables pour les tests."""

    probe: Callable[[int], bool] = port_listening
    images: Callable[[], tuple[str, ...]] = process_images
    identities: Callable[[], tuple[ProcessIdentity, ...]] = process_identities
    last_account: Callable[[str, int, str], bool | None] = holds_account

    def open_ports(self) -> tuple[int, ...]:
        return tuple(port for port in INTERNAL_SERVER_PORTS if self.probe(port))

    def running_terminals(self) -> tuple[str, ...]:
        return tuple(image for image in self.images() if _is_terminal(image))

    def terminal_processes(self) -> tuple[ProcessIdentity, ...]:
        return tuple(found for found in self.identities() if _is_terminal(found.image))

    def holds_account(self, terminal_path: str, login: int, server: str) -> bool | None:
        return self.last_account(terminal_path, login, server)


def _is_terminal(image: str) -> bool:
    return PureWindowsPath(image).name.lower() == TERMINAL_IMAGE
