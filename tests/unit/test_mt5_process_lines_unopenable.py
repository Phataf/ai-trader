"""Processus non ouvrables dans la relecture Python (relecture du code D12 par le chantier 6, R3 ; arbitrage de
Principal du 2026-12-20, voie a).

Le lecteur prend la liste des processus dans un instantané, qui donne le PID et le nom d'exécutable sans ouvrir aucun
processus. Un processus qu'il ne peut pas ouvrir n'est plus omis : il sort avec son nom et une ligne illisible. Un
PowerShell dans ce cas compte donc comme conflit, comme dans l'enveloppe (``Win32_Process``, ligne nulle). Aucune
élévation, aucun droit nouveau : l'ouverture reste une requête limitée.
"""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from traderia.mt5 import d12_launch as d12
from traderia.mt5 import process_lines as lines
from traderia.mt5.host import HostUnreadableError
from traderia.mt5.process_lines import ProcessLine

pytestmark = pytest.mark.unit

OWN_PID = 7000
OPENABLE = {
    20: ("C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe", "powershell.exe -NoProfile"),
    21: ("C:\\Python\\python.exe", None),  # ouvert, ligne illisible
}


def _lines(monkeypatch: pytest.MonkeyPatch, snapshot: list[tuple[int, str]]) -> tuple[ProcessLine, ...]:
    """``process_lines`` sur un instantané et des ouvertures simulés : seuls les PID d'``OPENABLE`` s'ouvrent."""

    def open_line(_api: object, pid: int) -> tuple[str, str | None] | None:
        return OPENABLE.get(pid)

    monkeypatch.setattr(lines, "_api", object)
    monkeypatch.setattr(lines, "_snapshot", lambda _api: tuple(snapshot))
    monkeypatch.setattr(lines, "_open_line", open_line)
    return lines.process_lines()


def test_an_unopenable_powershell_is_kept_with_an_unreadable_line(monkeypatch: pytest.MonkeyPatch) -> None:
    found = _lines(monkeypatch, [(30, "powershell.exe"), (31, "pwsh.exe")])
    assert found == (
        ProcessLine(pid=30, image="powershell.exe", command_line=None),
        ProcessLine(pid=31, image="pwsh.exe", command_line=None),
    )
    assert d12.exclusion_reasons(found, OWN_PID) == ("POWERSHELL_UNREADABLE",)


def test_an_unopenable_other_program_is_kept_and_blocks_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    found = _lines(monkeypatch, [(4, "System"), (40, "svchost.exe"), (41, "MsMpEng.exe")])
    assert [line.command_line for line in found] == [None, None, None]
    assert d12.exclusion_reasons(found, OWN_PID) == ()


def test_an_openable_process_keeps_its_full_image_and_line(monkeypatch: pytest.MonkeyPatch) -> None:
    found = _lines(monkeypatch, [(20, "powershell.exe"), (21, "python.exe")])
    assert found == (
        ProcessLine(pid=20, image=OPENABLE[20][0], command_line="powershell.exe -NoProfile"),
        ProcessLine(pid=21, image=OPENABLE[21][0], command_line=None),
    )
    assert d12.exclusion_reasons(found, OWN_PID) == ()


def test_its_own_unopenable_process_is_never_a_conflict(monkeypatch: pytest.MonkeyPatch) -> None:
    found = _lines(monkeypatch, [(OWN_PID, "powershell.exe")])
    assert d12.exclusion_reasons(found, OWN_PID) == ()


def test_an_unreadable_snapshot_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    def unreadable(_api: object) -> tuple[tuple[int, str], ...]:
        raise HostUnreadableError("processus : instantané illisible")

    monkeypatch.setattr(lines, "_api", object)
    monkeypatch.setattr(lines, "_snapshot", unreadable)
    with pytest.raises(HostUnreadableError):
        lines.process_lines()


def _api_double(*, snapshot: Any, first: bool) -> Any:
    closed: list[object] = []

    def close(handle: object) -> bool:
        closed.append(handle)
        return True

    kernel32 = SimpleNamespace(
        CreateToolhelp32Snapshot=lambda flags, pid: snapshot,
        Process32FirstW=lambda handle, entry: first,
        Process32NextW=lambda handle, entry: False,
        CloseHandle=close,
    )
    return SimpleNamespace(kernel32=kernel32, closed=closed)


def test_an_invalid_snapshot_handle_is_unreadable() -> None:
    api = _api_double(snapshot=ctypes.c_void_p(-1).value, first=True)
    with pytest.raises(HostUnreadableError):
        lines._snapshot(api)
    assert api.closed == []  # rien à fermer


def test_an_empty_snapshot_is_unreadable_and_closed() -> None:
    api = _api_double(snapshot=1234, first=False)
    with pytest.raises(HostUnreadableError):
        lines._snapshot(api)  # une liste vide n'est jamais « rien en cours »
    assert api.closed == [1234]


def test_the_snapshot_is_closed_even_when_reading_it_fails() -> None:
    api = _api_double(snapshot=1234, first=True)

    def failing(handle: object, entry: object) -> bool:
        raise OSError("lecture interrompue")

    api.kernel32.Process32NextW = failing
    with pytest.raises(OSError, match="lecture interrompue"):
        lines._snapshot(api)
    assert api.closed == [1234]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows")
def test_on_windows_the_snapshot_names_its_own_process_without_opening_it() -> None:
    names = dict(lines._snapshot(lines._api()))
    assert names[os.getpid()].lower().startswith("python")


@pytest.mark.skipif(sys.platform == "win32", reason="hors de Windows seulement")
def test_outside_windows_the_api_is_unreadable() -> None:
    with pytest.raises(HostUnreadableError):
        lines._api()


def test_no_new_access_right_is_asked() -> None:
    source = Path(lines.__file__).read_text("utf-8")
    assert "_QUERY_LIMITED: Final = 0x1000" in source
    assert "OpenProcess(_QUERY_LIMITED," in source
    for right in ("0x1F0FFF", "PROCESS_ALL_ACCESS", "0x0400", "0x0010", "SeDebugPrivilege", "AdjustTokenPrivileges"):
        assert right not in source
