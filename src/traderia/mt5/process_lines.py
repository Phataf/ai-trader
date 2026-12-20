"""Ligne de commande des processus du poste, pour l'exclusion mutuelle de D12 et de l'observation périodique (fiche
D12, § 7 bis).

Lecture seule, par l'API Windows (``ctypes``), sans commande externe ni dépendance, comme ``host.py`` :

- la liste vient d'un instantané (``CreateToolhelp32Snapshot``), qui donne le PID et le nom d'exécutable de chaque
  processus sans en ouvrir aucun ; l'instantané est toujours fermé, même en cas d'erreur ;
- chaque processus est ouvert pour une requête limitée seulement (``PROCESS_QUERY_LIMITED_INFORMATION``) : aucun
  autre droit, aucune élévation, aucun processus modifié ;
- son image est lue par ``QueryFullProcessImageNameW`` et sa ligne de commande par ``NtQueryInformationProcess``
  (classe ``ProcessCommandLineInformation``). Une ligne qui ne se lit pas vaut ``None`` : « illisible », jamais
  « vide » ;
- un processus qu'on ne peut pas ouvrir, ou dont l'image ne se lit pas, n'est **pas omis** : il sort avec son nom
  d'exécutable et une ligne ``None`` (relecture du code D12 par le chantier 6, R3). Un PowerShell dans ce cas compte
  donc comme conflit, comme dans l'enveloppe (``Win32_Process``, ligne nulle).

La ligne lue n'est jamais journalisée ni écrite : elle peut nommer le compte Windows. Seuls le motif, le PID et l'image
sortent de ce qui l'utilise. Un instantané illisible ou vide lève ``HostUnreadableError`` : il n'est jamais pris pour
« rien en cours ».
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Final

from .host import HostUnreadableError

_QUERY_LIMITED: Final = 0x1000  # PROCESS_QUERY_LIMITED_INFORMATION : aucun autre droit
_COMMAND_LINE_CLASS: Final = 60  # ProcessCommandLineInformation (Windows 8.1 et suivants)
_MAX_PATH: Final = 32768
_MAX_LINE_BYTES: Final = 1 << 20  # au-delà, la ligne est tenue pour illisible
_SNAPPROCESS: Final = 0x00000002  # TH32CS_SNAPPROCESS : la liste des processus seulement
_INVALID_HANDLE: Final = ctypes.c_void_p(-1).value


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


class _ProcessEntry(ctypes.Structure):
    """``PROCESSENTRY32W`` : seuls le PID et le nom d'exécutable servent."""

    _fields_ = (
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ProcessID", wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.c_size_t),
        ("th32ModuleID", wintypes.DWORD),
        ("cntThreads", wintypes.DWORD),
        ("th32ParentProcessID", wintypes.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wintypes.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    )


def _api() -> Any:
    """Fonctions de ``kernel32`` et ``ntdll`` utilisées, typées ; Windows seulement."""
    if sys.platform != "win32":
        raise HostUnreadableError("processus : Windows seulement")
    kernel32 = _dll("kernel32")
    ntdll = _dll("ntdll")
    dword, handle = wintypes.DWORD, wintypes.HANDLE
    entry = ctypes.POINTER(_ProcessEntry)
    kernel32.CreateToolhelp32Snapshot.argtypes, kernel32.CreateToolhelp32Snapshot.restype = [dword, dword], handle
    kernel32.Process32FirstW.argtypes, kernel32.Process32FirstW.restype = [handle, entry], wintypes.BOOL
    kernel32.Process32NextW.argtypes, kernel32.Process32NextW.restype = [handle, entry], wintypes.BOOL
    kernel32.OpenProcess.argtypes, kernel32.OpenProcess.restype = [dword, wintypes.BOOL, dword], handle
    kernel32.QueryFullProcessImageNameW.argtypes = [handle, dword, wintypes.LPWSTR, ctypes.POINTER(dword)]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes, kernel32.CloseHandle.restype = [handle], wintypes.BOOL
    query = ntdll.NtQueryInformationProcess
    query.argtypes = [handle, wintypes.ULONG, ctypes.c_void_p, wintypes.ULONG, ctypes.POINTER(wintypes.ULONG)]
    query.restype = wintypes.LONG
    return SimpleNamespace(kernel32=kernel32, query=query)


def _snapshot(api: Any) -> tuple[tuple[int, str], ...]:
    """PID et nom d'exécutable de chaque processus, sans en ouvrir aucun ; l'instantané est toujours fermé."""
    snapshot = api.kernel32.CreateToolhelp32Snapshot(_SNAPPROCESS, 0)
    if not snapshot or snapshot == _INVALID_HANDLE:
        raise HostUnreadableError("processus : instantané illisible")
    try:
        entry = _ProcessEntry()
        entry.dwSize = ctypes.sizeof(_ProcessEntry)
        found: list[tuple[int, str]] = []
        more = api.kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
        while more:
            found.append((int(entry.th32ProcessID), entry.szExeFile))
            more = api.kernel32.Process32NextW(snapshot, ctypes.byref(entry))
    finally:
        api.kernel32.CloseHandle(snapshot)
    if not found:
        raise HostUnreadableError("processus : instantané vide")
    return tuple(found)


def _open_line(api: Any, pid: int) -> tuple[str, str | None] | None:
    """Image et ligne d'un processus ouvert en requête limitée ; ``None`` s'il ne s'ouvre pas ou si l'image est
    illisible."""
    handle = api.kernel32.OpenProcess(_QUERY_LIMITED, False, pid)
    if not handle:
        return None
    try:
        image = ctypes.create_unicode_buffer(_MAX_PATH)
        size = wintypes.DWORD(_MAX_PATH)
        if not api.kernel32.QueryFullProcessImageNameW(handle, 0, image, ctypes.byref(size)):
            return None
        return image.value, _command_line(api.query, handle)
    finally:
        api.kernel32.CloseHandle(handle)


def process_lines() -> tuple[ProcessLine, ...]:
    """PID, image et ligne de commande de chaque processus de l'instantané ; un processus non ouvrable garde son nom
    d'exécutable et une ligne ``None``."""
    api = _api()
    found = []
    for pid, name in _snapshot(api):
        opened = _open_line(api, pid)
        if opened is None:
            found.append(ProcessLine(pid=pid, image=name, command_line=None))
        else:
            found.append(ProcessLine(pid=pid, image=opened[0], command_line=opened[1]))
    return tuple(found)
