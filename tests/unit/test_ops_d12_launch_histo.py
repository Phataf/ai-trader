"""Enveloppe de D12 : refus d'une lecture HISTO-XM en cours et PowerShell ISE reconnu (corrections avant lancement,
point b). Preuves statiques, plus, sous Windows, ses fonctions extraites du script et appelées seules contre des tables
de processus synthétiques, comme dans ``test_ops_d12_launch_script.py``.

Aucun processus réel n'est lancé ni lu : une fonction ``Get-CimInstance`` définie avant l'appel prime sur l'applet de
commande et rend la table du test.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.ops_loop_support import fake_cim_instance, with_a_free_pid
from traderia.mt5 import d12_launch as d12

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "ops" / "windows" / "d12-launch.ps1"
WINDOWS = pytest.mark.skipif(
    sys.platform != "win32" or shutil.which("powershell.exe") is None, reason="PowerShell Windows"
)


def _text() -> str:
    return SCRIPT.read_text(encoding="utf-8-sig")


def _function(name: str) -> str:
    text = _text()
    body = text[text.index(f"function {name}") :]
    end = re.search(r"^}\r?$", body, re.MULTILINE)
    assert end is not None, name
    return body[: end.end()]


def _variable(name: str) -> str:
    found: list[str] = re.findall(rf"^\${name} = '([^']*)'\r?$", _text(), re.MULTILINE)
    assert len(found) == 1, name
    return found[0]


def test_the_wrapper_names_histo_like_the_module() -> None:
    assert _variable("HistoModule") == d12.HISTO_MODULE
    assert _variable("HistoWrapperScript") == d12.HISTO_WRAPPER_SCRIPT


def test_histo_is_refused_at_both_checks_after_the_d11_python_rule() -> None:
    check = _function("Assert-NothingRunning")
    python = check.index("'AUTRE_PROCESSUS_PYTHON'")
    histo = check.index("'HISTO_EN_COURS'")
    observation = check.index("'OBSERVATION_EN_COURS'")
    assert python < histo < observation
    assert "Get-HistoConflicts" in check
    assert "Get-ObservationConflicts" in check


def test_the_histo_refusal_names_processes_by_pid_and_image_only() -> None:
    conflicts = _function("Get-HistoConflicts")
    assert "Write-Host" not in conflicts and "Write-Issue" not in conflicts
    assert "Start-Process" not in conflicts and "Stop-Process" not in conflicts


# --- sous Windows : fonctions extraites, tables synthétiques ---------------------------------------------------------


def _powershell(functions: tuple[str, ...], prelude: str, call: str) -> str:
    """Extrait les fonctions nommées du script par l'AST, les définit après ``prelude``, puis évalue ``call``."""
    names = ", ".join(f"'{name}'" for name in functions)
    command = (
        "$t = $null; $e = $null; "
        f"$ast = [System.Management.Automation.Language.Parser]::ParseFile('{SCRIPT}', [ref]$t, [ref]$e); "
        f"{prelude}; "
        f"foreach ($n in @({names})) {{ "
        "$f = $ast.Find({ param($x) $x -is [System.Management.Automation.Language.FunctionDefinitionAst] "
        "-and $x.Name -eq $n }, $true); . ([scriptblock]::Create($f.Extent.Text)) }; "
        f"{call}"
    )
    done = with_a_free_pid(
        lambda: subprocess.run(  # noqa: S603 - PowerShell du système, fonctions extraites, table synthétique
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _ps(value: object) -> str:
    if value is None:
        return "$null"
    if isinstance(value, int):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


def _table(rows: list[dict[str, object]]) -> str:
    items = ", ".join(
        "[pscustomobject]@{ " + "; ".join(f"{key} = {_ps(value)}" for key, value in row.items()) + " }" for row in rows
    )
    return fake_cim_instance(items)


def _pids(function: str, rows: list[dict[str, object]], prelude: str) -> list[int]:
    out = _powershell(
        (function,),
        _table(rows) + "; " + prelude,
        f"ConvertTo-Json -Compress @(@({function}) | ForEach-Object {{ [int]$_.ProcessId }})",
    )
    found: list[int] = json.loads(out) or []
    return sorted(found)


def _histo_names() -> str:
    return f"$HistoModule = '{d12.HISTO_MODULE}'; $HistoWrapperScript = '{d12.HISTO_WRAPPER_SCRIPT}'"


OBSERVATION_NAMES = (
    f"$ObservationLoopScript = '{d12.OBSERVATION_LOOP_SCRIPT}'; "
    f"$ObservationLaunchScript = '{d12.OBSERVATION_LAUNCH_SCRIPT}'"
)

HISTO_PS = {"ProcessId": 20, "Name": "powershell.exe", "CommandLine": "powershell.exe -File .\\histo-launch.ps1 -X"}
HISTO_ISE = {"ProcessId": 21, "Name": "powershell_ise.exe", "CommandLine": "powershell_ise.exe C:\\d\\histo-launch.ps1"}
HISTO_UV = {"ProcessId": 22, "Name": "uv.exe", "CommandLine": "uv run --no-sync python -m traderia.mt5.histo_launch"}
HISTO_PY = {"ProcessId": 23, "Name": "python.exe", "CommandLine": "python -m TRADERIA.MT5.HISTO_LAUNCH"}
EDITOR = {"ProcessId": 24, "Name": "notepad.exe", "CommandLine": "notepad.exe C:\\d\\histo-launch.ps1"}
CONSOLE = {"ProcessId": 25, "Name": "powershell.exe", "CommandLine": '"C:\\W\\powershell.exe"'}
UNREADABLE_OTHER = {"ProcessId": 26, "Name": "svchost.exe", "CommandLine": None}
ISE_UNREADABLE = {"ProcessId": 27, "Name": "powershell_ise.exe", "CommandLine": None}
ISE_LOOP = {
    "ProcessId": 28,
    "Name": "powershell_ise.exe",
    "CommandLine": "powershell_ise.exe C:\\d\\observation-loop.ps1",
}
ISE_CONSOLE = {"ProcessId": 29, "Name": "PowerShell_ISE.exe", "CommandLine": '"C:\\W\\powershell_ise.exe"'}


@WINDOWS
@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([], []),
        ([EDITOR, CONSOLE, UNREADABLE_OTHER, ISE_CONSOLE], []),
        ([HISTO_PS], [20]),
        ([HISTO_ISE], [21]),
        ([HISTO_UV], [22]),
        ([HISTO_PY], [23]),
        ([HISTO_PS, HISTO_ISE, HISTO_UV, HISTO_PY, EDITOR, CONSOLE], [20, 21, 22, 23]),
    ],
    ids=["vide", "aucun", "powershell", "ise", "uv", "python", "tous"],
)
def test_the_histo_conflicts_on_a_synthetic_table(rows: list[dict[str, object]], expected: list[int]) -> None:
    assert _pids("Get-HistoConflicts", rows, _histo_names()) == expected


@WINDOWS
def test_its_own_process_is_never_a_histo_conflict() -> None:
    prelude = (
        "function Get-CimInstance { param($ClassName, $Filter) return @([pscustomobject]@{ ProcessId = $PID; "
        "Name = 'powershell.exe'; CommandLine = 'powershell.exe -m traderia.mt5.histo_launch histo-launch.ps1' }) }; "
        + _histo_names()
    )
    out = _powershell(("Get-HistoConflicts",), prelude, "@(Get-HistoConflicts).Count")
    assert out == "0"


@WINDOWS
@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([ISE_CONSOLE], []),
        ([ISE_UNREADABLE], [27]),
        ([ISE_LOOP], [28]),
        ([ISE_UNREADABLE, ISE_LOOP, ISE_CONSOLE], [27, 28]),
    ],
    ids=["ise-console", "ise-illisible", "ise-boucle", "ise-trois"],
)
def test_powershell_ise_counts_in_the_observation_conflicts(rows: list[dict[str, object]], expected: list[int]) -> None:
    assert _pids("Get-ObservationConflicts", rows, OBSERVATION_NAMES) == expected
