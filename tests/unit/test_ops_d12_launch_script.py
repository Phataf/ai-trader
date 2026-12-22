"""Enveloppe PowerShell de D12 (``ops/windows/d12-launch.ps1`` ; fiche D12 v1.4, § 7 bis) : preuves statiques, plus,
sous Windows, ses fonctions extraites du script et appelées seules contre des tables de processus synthétiques.

Aucun processus réel n'est lancé ni lu : une fonction ``Get-CimInstance`` définie avant l'appel prime sur l'applet de
commande et rend la table du test. Ce que ces tests ne prouvent pas : le comportement réel de l'interruption.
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
D11_SCRIPT = ROOT / "ops" / "windows" / "observation-launch.ps1"
WINDOWS = pytest.mark.skipif(
    sys.platform != "win32" or shutil.which("powershell.exe") is None, reason="PowerShell Windows"
)


def _text() -> str:
    return SCRIPT.read_text(encoding="utf-8-sig")


def _code() -> str:
    """Le script sans ses commentaires de ligne."""
    return "\n".join(line for line in _text().splitlines() if not line.lstrip().startswith("#"))


def _function(name: str, code: str | None = None) -> str:
    text = _code() if code is None else code
    body = text[text.index(f"function {name}") :]
    return body[: body.index("\n}") + 2]


# --- forme du fichier et lancement -----------------------------------------------------------------------------------


def test_the_script_is_saved_with_a_bom_and_crlf() -> None:
    raw = SCRIPT.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # PowerShell 5.1 lit un fichier sans BOM dans la page de code ANSI
    assert raw.count(b"\n") == raw.count(b"\r\n")


def test_the_script_launches_the_d12_module_once_through_uv_without_sync() -> None:
    code = _code()
    assert code.count("Start-Process") == 1
    assert "'run', '--no-sync', 'python', '-m', $D12Module," in code
    assert f"$D12Module = '{d12.D12_MODULE}'" in code
    assert "'--accounts', ('\"' + $Accounts + '\"'), '--compliance', ('\"' + $Compliance + '\"')" in code
    for name in ("Accounts", "Compliance", "Rapport"):
        assert re.search(rf"\[Parameter\(Mandatory = \$true\)\]\s*\[string\]\${name}", code), name


def test_the_script_never_tolerates_the_api_and_is_scheduled_nowhere() -> None:
    text = _text()
    assert "TolererApiServe" not in _code()  # D12 garde la détection exacte de D11 : l'API reste arrêtée
    for word in ("Register-ScheduledTask", "schtasks", "New-Service", "sc.exe", "nssm", "Start-Job", "Register-Object"):
        assert word not in text


def test_the_wait_is_60_seconds_and_the_launch_is_bounded_at_120_seconds() -> None:
    code = _code()
    assert "$AttentePrudentielleSecondes = 60" in code and "$DelaiSecondes = 120" in code
    assert code.count("Start-Sleep") == 1
    sleep = code.index("Start-Sleep -Seconds $AttentePrudentielleSecondes")
    first = code.index("Assert-NothingRunning -verification 'avant_attente'")
    second = code.index("Assert-NothingRunning -verification 'apres_attente'")
    assert first < sleep < second < code.index("Start-Process")
    assert "WaitForExit($DelaiSecondes * 1000)" in code


def test_the_interruption_never_stops_the_terminal() -> None:
    code = _code()
    assert code.count("Stop-Process") == 1
    assert "if ($cible.Name -ieq $ImageTerminal) { continue }" in code
    assert "if ($enfant.Name -ieq $ImageTerminal) { continue }" in _function("Get-D12Processes")


def test_the_d11_detection_of_python_processes_is_kept_word_for_word() -> None:
    d11 = D11_SCRIPT.read_text(encoding="utf-8-sig")
    d11_code = "\n".join(line for line in d11.splitlines() if not line.lstrip().startswith("#"))
    assert _function("Get-ProjectPythonProcesses") == _function("Get-ProjectPythonProcesses", d11_code)


def test_the_conformity_check_comes_before_any_other_read_or_write() -> None:
    code = _code()
    check = code.index("if (-not (Test-ConformingLaunch")
    for later in ("Resolve-Path", "Test-Path", "Write-Issue (", "Get-ProjectPythonProcesses)", "Start-Process"):
        assert check < code.index(later), later
    refusal = code[check : code.index("}", check)]
    assert "exit 2" in refusal and "Write-Issue" not in refusal


def test_the_refusal_names_processes_by_pid_and_image_only() -> None:
    refusal = _function("Write-Refusal")
    assert "pid = [int]$p.ProcessId; image = [string]$p.Name" in refusal
    assert "CommandLine" not in refusal and "ExecutablePath" not in refusal
    assert "exit 2" in refusal and "Start-Process" not in refusal and "Stop-Process" not in refusal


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


def _table(rows: list[dict[str, object]]) -> str:
    """Une fonction ``Get-CimInstance`` qui rend la table synthétique, quel que soit le filtre."""
    items = ", ".join(
        "[pscustomobject]@{ " + "; ".join(f"{key} = {_ps(value)}" for key, value in row.items()) + " }" for row in rows
    )
    return fake_cim_instance(items)


def _ps(value: object) -> str:
    if value is None:
        return "$null"
    if isinstance(value, int):
        return str(value)
    return "'" + str(value).replace("'", "''") + "'"


LOOP = {"ProcessId": 10, "Name": "powershell.exe", "CommandLine": "powershell.exe -File C:\\d\\observation-loop.ps1"}
D11_PS = {"ProcessId": 11, "Name": "pwsh.exe", "CommandLine": "pwsh -File .\\ops\\windows\\observation-launch.ps1"}
UNREADABLE_PS = {"ProcessId": 12, "Name": "powershell.exe", "CommandLine": None}
CONSOLE = {"ProcessId": 13, "Name": "powershell.exe", "CommandLine": '"C:\\W\\powershell.exe"'}
OTHER = {"ProcessId": 14, "Name": "svchost.exe", "CommandLine": None}


@WINDOWS
@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ([], []),
        ([CONSOLE, OTHER], []),
        ([LOOP], [10]),
        ([D11_PS], [11]),
        ([UNREADABLE_PS], [12]),
        ([LOOP, D11_PS, UNREADABLE_PS, CONSOLE, OTHER], [10, 11, 12]),
    ],
)
def test_the_observation_conflicts_on_a_synthetic_table(rows: list[dict[str, object]], expected: list[int]) -> None:
    prelude = (
        _table(rows)
        + f"; $ObservationLoopScript = '{d12.OBSERVATION_LOOP_SCRIPT}'"
        + f"; $ObservationLaunchScript = '{d12.OBSERVATION_LAUNCH_SCRIPT}'"
    )
    out = _powershell(
        ("Get-ObservationConflicts",),
        prelude,
        "ConvertTo-Json -Compress @(@(Get-ObservationConflicts) | ForEach-Object { [int]$_.ProcessId })",
    )
    assert sorted(json.loads(out) or []) == expected


@WINDOWS
def test_its_own_process_is_never_a_conflict() -> None:
    prelude = (
        "function Get-CimInstance { param($ClassName, $Filter) "
        "return @([pscustomobject]@{ ProcessId = $PID; Name = 'powershell.exe'; CommandLine = $null }) }"
        + f"; $ObservationLoopScript = '{d12.OBSERVATION_LOOP_SCRIPT}'"
        + f"; $ObservationLaunchScript = '{d12.OBSERVATION_LAUNCH_SCRIPT}'"
    )
    out = _powershell(("Get-ObservationConflicts",), prelude, "@(Get-ObservationConflicts).Count")
    assert out == "0"


CONFORMING = [
    "powershell.exe -NoProfile -File .\\ops\\windows\\d12-launch.ps1 -Accounts a -Compliance c -Rapport r.json",
    '"C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe" -NoProfile -File C:\\d\\d12-launch.ps1',
    'powershell -NoProfile -File "C:\\un dossier\\ops\\windows\\d12-launch.ps1" -Rapport r.json',
]
NOT_CONFORMING = [
    None,
    "",
    '"C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"',  # console : la ligne ne nomme pas le script
    "powershell.exe -NoProfile -Command .\\ops\\windows\\d12-launch.ps1",
    "powershell.exe -NoProfile -EncodedCommand ZABpAHIA",
    "powershell.exe -File .\\ops\\windows\\d12-launch.ps1",  # sans -NoProfile
    "powershell.exe -NoProfile -File .\\ops\\windows\\observation-loop.ps1",
    "powershell.exe -NoProfile -File .\\ops\\windows\\d12-launch.ps1.bak",
]


def _conforming(line: str | None, invocation: str = "&") -> bool:
    prelude = f"$D12WrapperScript = '{d12.D12_WRAPPER_SCRIPT}'"
    out = _powershell(
        ("Test-ConformingLaunch",), prelude, f"Test-ConformingLaunch -ligne {_ps(line)} -invocation {_ps(invocation)}"
    )
    return out == "True"


@WINDOWS
@pytest.mark.parametrize("line", CONFORMING)
def test_the_runbook_form_is_a_conforming_launch(line: str) -> None:
    assert _conforming(line)


@WINDOWS
@pytest.mark.parametrize("line", NOT_CONFORMING)
def test_any_other_form_is_not_a_conforming_launch(line: str | None) -> None:
    assert not _conforming(line)


@WINDOWS
def test_a_dot_sourced_launch_is_not_conforming() -> None:
    assert not _conforming(CONFORMING[0], invocation=".")
