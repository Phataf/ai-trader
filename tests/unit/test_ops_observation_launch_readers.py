"""Exclusion mutuelle effective des lectures, côté lanceur (corrections avant lancement, point b).

Le lanceur, lancé seul ou par la boucle, refuse de démarrer, avant et après son attente prudentielle, quand un
PowerShell autre que lui-même et que son parent nomme une autre lecture : ``d12-launch.ps1``, ``histo-launch.ps1``,
``observation-loop.ps1`` ou ``observation-launch.ps1``, sans tenir compte de la casse ; un PowerShell illisible autre
que lui-même et son parent compte aussi (prudence, comme la boucle). Refus : issue « refusé », motif
``LECTURE_EN_COURS``, PID et image seulement, code 2, rien de lancé.

La fonction ``Get-OtherReaders`` est extraite du lanceur et appelée sur des tables synthétiques : aucun processus réel
n'est lu, rien n'est lancé.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from tests.ops_loop_support import LAUNCHER, LOOP_MODULE, WINDOWS, process, run_powershell

pytestmark = pytest.mark.unit

SELF = 8000
PARENT = 7990


def _function(name: str) -> str:
    text = LAUNCHER.read_text("utf-8-sig")
    match = re.search(rf"^function {name}\b.*?^\}}\r?$", text, re.MULTILINE | re.DOTALL)
    assert match is not None, name
    return match.group(0)


def _others(tmp_path: Path, table: list[dict[str, Any]]) -> list[int]:
    data = tmp_path / "table.json"
    data.write_text(json.dumps(table), encoding="utf-8")
    script = (
        "Set-StrictMode -Version Latest\n$ErrorActionPreference = 'Stop'\n"
        + _function("Get-OtherReaders")
        # PowerShell 5.1 rend le tableau JSON comme un seul objet : affecté d'abord, puis énuméré
        + f"\n$lu = Get-Content -LiteralPath '{data}' -Raw -Encoding UTF8 | ConvertFrom-Json\n$table = @($lu)\n"
        + f"$r = @(Get-OtherReaders -tous $table -soi {SELF} -parent {PARENT})\n"
        + "Write-Output ('PIDS=' + ((@($r | ForEach-Object { [int]$_.ProcessId })) -join ','))\n"
    )
    out = run_powershell(script, tmp_path)
    assert out.returncode == 0, out.stderr
    line = next(text for text in out.stdout.splitlines() if text.startswith("PIDS="))
    return [int(pid) for pid in line[5:].split(",") if pid]


def _shell(pid: int, line: str | None, name: str = "powershell.exe", parent: int = 1) -> dict[str, Any]:
    return process(pid, name, line, parent=parent)


@WINDOWS
@pytest.mark.parametrize(
    "line",
    [
        'powershell.exe -NoProfile -File "C:\\Depot\\ops\\windows\\d12-launch.ps1"',
        "powershell.exe -File C:\\Depot\\ops\\windows\\HISTO-LAUNCH.ps1",
        "powershell.exe -File C:\\Depot\\ops\\windows\\observation-loop.ps1 -Dossier d",
        "powershell.exe -File C:\\Depot\\ops\\windows\\observation-launch.ps1 -Rapport r.json",
        None,
    ],
    ids=["d12", "histo", "boucle", "autre_lanceur", "illisible"],
)
@pytest.mark.parametrize("name", ["powershell.exe", "pwsh.exe", "powershell_ise.exe"])
def test_another_read_is_found(tmp_path: Path, line: str | None, name: str) -> None:
    assert _others(tmp_path, [_shell(5000, line, name)]) == [5000]


@WINDOWS
def test_itself_its_parent_and_unrelated_processes_are_not_found(tmp_path: Path) -> None:
    table = [
        _shell(SELF, "powershell.exe -File C:\\Depot\\ops\\windows\\observation-launch.ps1 -Rapport r.json"),
        _shell(PARENT, "powershell.exe -File C:\\Depot\\ops\\windows\\observation-loop.ps1", parent=1),
        _shell(5001, "powershell.exe -File C:\\Outils\\sauvegarde.ps1"),
        process(5002, "python.exe", "python -m d12-launch.ps1", parent=1),  # pas un PowerShell : règle Python
        process(5003, "notepad.exe", None, parent=1),
    ]
    assert _others(tmp_path, table) == []


@WINDOWS
@pytest.mark.parametrize(
    "line",
    [
        "powershell.exe -File C:\\Depot\\ops\\windows\\observation-loop.ps1 -Dossier d",
        "powershell.exe",
        '"C:\\Program Files\\PowerShell\\7\\pwsh.exe" -NoLogo',
    ],
    ids=["boucle", "console", "console_chemin"],
)
def test_a_loop_or_console_parent_is_tolerated(tmp_path: Path, line: str) -> None:
    assert _others(tmp_path, [_shell(PARENT, line)]) == []


@WINDOWS
@pytest.mark.parametrize(
    "line",
    [
        'powershell.exe -NoProfile -File "C:\\Depot\\ops\\windows\\D12-Launch.ps1"',
        "powershell.exe -File C:\\Depot\\ops\\windows\\histo-launch.ps1",
        "powershell.exe -File C:\\Depot\\ops\\windows\\observation-launch.ps1 -Rapport r.json",
        None,
    ],
    ids=["enveloppe_d12", "enveloppe_histo", "autre_lanceur", "illisible"],
)
def test_a_reading_or_unreadable_parent_is_found(tmp_path: Path, line: str | None) -> None:
    # Une enveloppe D12 ou HISTO qui lancerait ce lanceur comme enfant est refusée ; un parent illisible aussi.
    assert _others(tmp_path, [_shell(PARENT, line)]) == [PARENT]


def test_the_launcher_refuses_before_and_after_its_wait_with_a_named_motive() -> None:
    text = LAUNCHER.read_text("utf-8-sig")
    calls = re.findall(r"Get-OtherReaders -tous \$\w+ -soi \$PID -parent \$parent\b", text)
    assert len(calls) == 2
    assert text.count("'LECTURE_EN_COURS'") == 1  # dans Write-ReadRefusal seul
    assert _function("Write-ReadRefusal").count("motif                  = 'LECTURE_EN_COURS'") == 1
    for moment in ("avant_attente", "apres_attente"):
        assert text.count(f"Write-ReadRefusal -verification '{moment}' -processus $lecteurs") == 1
        # le refus Python garde sa fonction et son motif de D11, inchangés
        assert text.count(f"Write-Refusal -verification '{moment}' -processus $autres") == 1
    assert _function("Write-Refusal").count("motif                  = 'AUTRE_PROCESSUS_PYTHON'") == 1


def test_the_launcher_and_the_loop_name_the_same_reads() -> None:
    launcher = _function("Get-OtherReaders")
    module = LOOP_MODULE.read_text("utf-8-sig")
    for constant in (
        "D12_WRAPPER_SCRIPT",
        "HISTO_WRAPPER_SCRIPT",
        "OBSERVATION_LOOP_SCRIPT",
        "OBSERVATION_LAUNCH_SCRIPT",
    ):
        match = re.search(rf"^Set-Variable -Name {constant} -Value '([^']+)' -Option Constant\r?$", module, re.M)
        assert match is not None, constant
        assert f"'{match.group(1)}'" in launcher, constant


def test_the_launcher_and_the_loop_know_the_same_powershell_images() -> None:
    images = "@('powershell.exe', 'pwsh.exe', 'powershell_ise.exe')"
    assert (
        LOOP_MODULE.read_text("utf-8-sig").count(f"Set-Variable -Name SHELL_IMAGES -Value {images} -Option Constant")
        == 1
    )
    launcher = _function("Get-OtherReaders")
    assert launcher.count(f"$coquilles = {images}") == 1
    assert launcher.count("-ieq") == 0  # les images ne se reconnaissent que par cette liste
