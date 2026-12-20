"""Ligne de commande des processus du poste, pour l'exclusion mutuelle de D12 et de l'observation périodique (fiche
D12, § 7 bis).

Lecture seule, par l'API Windows (``ctypes``), sans commande externe ni dépendance, comme ``host.py`` :

- chaque processus est ouvert pour une requête limitée seulement (``PROCESS_QUERY_LIMITED_INFORMATION``) ;
- son image est lue par ``QueryFullProcessImageNameW`` ; un processus qu'on ne peut pas ouvrir, ou dont l'image ne se
  lit pas, est omis, comme dans ``host.py`` ;
- sa ligne de commande est lue par ``NtQueryInformationProcess`` (classe ``ProcessCommandLineInformation``). Une ligne
  qui ne se lit pas vaut ``None`` : « illisible », jamais « vide ».

La ligne lue n'est jamais journalisée ni écrite : elle peut nommer le compte Windows. Seuls le motif, le PID et l'image
sortent de ce qui l'utilise. Une liste des processus illisible lève ``HostUnreadableError`` : elle n'est jamais prise
pour « rien en cours ».
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass
from typing import Any, Final

from .host import HostUnreadableError

_QUERY_LIMITED: Final = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION : aucun autre droit
_COMMAND_LINE_CLASS: Final = 60  # ProcessCommandLineInformation (Windows 8.1 et suivants)
_MAX_PATH: Final = 32768
_MAX_LINE_BYTES: Final = 1 << 20  # au-delà, la ligne est tenue pour illisible


@dataclass(frozen=True, slots=True, kw_only=True)
class ProcessLine:
    """Un processus : son PID, le chemin de son image et sa ligne de commande (``None`` : illisible)."""

    pid: int
    image: str
    command_line: str | None


class _UnicodeString(ctypes.Structure):
    _fields_ = (("Length", ctypes.c_ushort), ("MaximumLength", ctypes.c_ushort), ("Buffer", ctypes.c_void_p))


def _dll(name: str) -> Any:
    return ctypes.WinDLL(name, use_last_error=True)  # type: ignore[attr-defined,unused-ignore]


def _command_line(query: Any, handle: Any) -> str | None:
    """Ligne de commande d'un processus ouvert, ou ``None`` si elle ne se lit pas."""
    size = wintypes.ULONG(0)
    query(handle, _COMMAND_LINE_CLASS, None, 0, ctypes.byref(size))  # première demande : la taille seulement
    if not ctypes.sizeof(_UnicodeString) <= size.value <= _MAX_LINE_BYTES:
        return None
    buffer = ctypes.create_string_buffer(size.value)
    if query(handle, _COMMAND_LINE_CLASS, buffer, size.value, ctypes.byref(size)) != 0:
        return None
    text = _UnicodeString.from_buffer(buffer)
    if not text.Buffer:
        return None
    return ctypes.wstring_at(text.Buffer, text.Length // 2)


def process_lines() -> tuple[ProcessLine, ...]:
    """PID, image et ligne de commande de chaque processus que le compte courant peut interroger."""
    if sys.platform != "win32":
        raise HostUnreadableError("processus : Windows seulement")
    kernel32 = _dll("kernel32")
    ntdll = _dll("ntdll")
    dword = wintypes.DWORD
    kernel32.K32EnumProcesses.argtypes = [ctypes.POINTER(dword), dword, ctypes.POINTER(dword)]
    kernel32.K32EnumProcesses.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes, kernel32.OpenProcess.restype = [dword, wintypes.BOOL, dword], wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, dword, wintypes.LPWSTR, ctypes.POINTER(dword)]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes, kernel32.CloseHandle.restype = [wintypes.HANDLE], wintypes.BOOL
    query = ntdll.NtQueryInformationProcess
    query.argtypes = [wintypes.HANDLE, wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
    query.restype = wintypes.LONG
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
            image = ctypes.create_unicode_buffer(_MAX_PATH)
            size = dword(_MAX_PATH)
            if kernel32.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size)):
                found.append(ProcessLine(pid=int(pid), image=image.value, command_line=_command_line(query, handle)))
        finally:
            kernel32.CloseHandle(handle)
    return tuple(found)
