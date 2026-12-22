"""Enveloppe PowerShell de HISTO-XM (``ops/windows/histo-launch.ps1`` ; fiche v2.6, § 6) : preuves statiques, comparées
à l'enveloppe de D12, son modèle, plus, sous Windows, ses fonctions extraites et appelées seules contre des tables de
processus synthétiques.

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
from traderia.mt5 import histo_launch as histo

pytestmark = pytest.mark.unit

OPS = Path(__file__).resolve().parents[2] / "ops" / "windows"
SCRIPT = OPS / "histo-launch.ps1"
D12_SCRIPT = OPS / "d12-launch.ps1"
WINDOWS = pytest.mark.skipif(
    sys.platform != "win32" or shutil.which("powershell.exe") is None, reason="PowerShell Windows"
)


def _code(path: Path = SCRIPT) -> str:
    """Le script sans ses commentaires de ligne."""
    lines = path.read_text(encoding="utf-8-sig").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#"))


def _function(name: str, path: Path = SCRIPT) -> str:
    code = _code(path)
    body = code[code.index(f"function {name}") :]
    return body[: body.index("\n}") + 2]


# --- forme du fichier et lancement -----------------------------------------------------------------------------------


def test_the_script_is_saved_with_a_bom_and_crlf() -> None:
    raw = SCRIPT.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # PowerShell 5.1 lit un fichier sans BOM dans la page de code ANSI
    assert raw.count(b"\n") == raw.count(b"\r\n")


def test_the_script_launches_the_module_once_through_uv_without_sync() -> None:
    code = _code()
    assert code.count("Start-Process") == 1
    assert "'run', '--no-sync', 'python', '-m', $HistoModule," in code
    assert f"$HistoModule = '{histo.HISTO_MODULE}'" in code
    assert f"$HistoWrapperScript = '{histo.HISTO_WRAPPER_SCRIPT}'" in code
    assert "'--accounts', ('\"' + $Accounts + '\"'), '--compliance', ('\"' + $Compliance + '\"')," in code
    assert "('--server-utc-offset-seconds=' + $EcartSecondes)," in code
    assert "('--server-offset-measured-at=' + $EcartMesureLe)" in code
    for name in ("Accounts", "Compliance", "Rapport", "EcartSecondes", "EcartMesureLe"):
        assert re.search(rf"\[Parameter\(Mandatory = \$true\)\]\s*\[string\]\${name}", code), name


def test_the_script_never_tolerates_the_api_is_scheduled_nowhere_and_offers_no_output_root() -> None:
    text = SCRIPT.read_text(encoding="utf-8-sig")
    assert "TolererApiServe" not in _code()
    assert "TraderIA\\histo" not in _code()  # la racine de sortie est dans le module, et nulle part ailleurs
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


def test_the_refusals_of_form_and_elevation_come_before_any_other_read_or_write() -> None:
    code = _code()
    form = code.index("if (-not (Test-ConformingLaunch")
    elevated = code.index("if (Test-ElevatedConsole)")
    offset = code.index("if ($EcartSecondes -cnotmatch")
    assert form < elevated < offset
    for later in ("Resolve-Path", "Test-Path", "Write-Issue (", "Get-ProjectPythonProcesses)", "Start-Process"):
        assert offset < code.index(later), later
    for start in (form, elevated):
        refusal = code[start : code.index("}", start)]
        assert "exit 2" in refusal and "Write-Issue" not in refusal


def test_what_is_common_with_the_d12_wrapper_is_kept_word_for_word() -> None:
    for name in (
        "Get-OwnCommandLine",
        "Write-Issue",
        "Get-ProjectPythonProcesses",
        "Get-ObservationConflicts",
        "Format-Utc",
    ):
        assert _function(name) == _function(name, D12_SCRIPT), name
    ours = _function("Get-HistoProcesses").replace("Get-HistoProcesses", "Get-D12Processes")
    assert ours == _function("Get-D12Processes", D12_SCRIPT)
    d12_refusal = _function("Write-Refusal", D12_SCRIPT).replace("D12 refusée", "HISTO-XM refusée")
    assert _function("Write-Refusal") == d12_refusal


def test_the_interruption_never_stops_the_terminal_and_nothing_is_launched_again() -> None:
    code = _code()
    assert code.count("Stop-Process") == 1
    assert "if ($cible.Name -ieq $ImageTerminal) { continue }" in code
    assert "if ($enfant.Name -ieq $ImageTerminal) { continue }" in _function("Get-HistoProcesses")


def test_the_conflicts_are_checked_in_order_at_both_checks() -> None:
    check = _function("Assert-NothingRunning")
    order = [
        check.index(f"'{reason}'") for reason in ("AUTRE_PROCESSUS_PYTHON", "D12_EN_COURS", "OBSERVATION_EN_COURS")
    ]
    assert order == sorted(order)


# --- sous Windows : fonctions extraites, tables synthétiques ---------------------------------------------------------


def _powershell(functions: tuple[str, ...], prelude: str, call: str) -> str:
    """Extrait les fonctions nommées du script par l'AST, les définit après ``prelude``, puis évalue ``call``."""
    names = ", ".join(f"'{name}'" for name in functions)
    command = (
        "$ErrorActionPreference = 'Stop'; $t = $null; $e = $null; "
        f"$ast = [System.Management.Automation.Language.Parser]::ParseFile('{SCRIPT}', [ref]$t, [ref]$e); "
        "if ($e.Count -ne 0) { throw 'analyse' }; "
        f"{prelude}; "
        f"foreach ($n in @({names})) {{ "
        "$f = $ast.Find({ param($x) $x -is [System.Management.Automation.Language.FunctionDefinitionAst] "
        "-and $x.Name -eq $n }, $true); . ([scriptblock]::Create($f.Extent.Text)) }; "
        f"{call}"
    )
    done = with_a_free_pid(
        lambda: subprocess.run(  # noqa: S603 - PowerShell du système, fonctions de lecture extraites, table synthétique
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


def _row(pid: int, name: str, line: str | None) -> dict[str, object]:
    return {"ProcessId": pid, "Name": name, "CommandLine": line}


D12_NAMES = f"$D12Module = '{d12.D12_MODULE}'; $D12WrapperScript = '{d12.D12_WRAPPER_SCRIPT}'"
D12_PS = _row(20, "powershell.exe", "powershell.exe -NoProfile -File .\\ops\\windows\\D12-Launch.ps1")
D12_ISE = _row(21, "powershell_ise.exe", "powershell_ise.exe C:\\d\\d12-launch.ps1")
D12_UV = _row(22, "uv.exe", "uv run --no-sync python -m traderia.mt5.d12_launch")
D12_PY = _row(23, "python.exe", "python -m traderia.mt5.d12_launch")
EDITOR = _row(24, "notepad.exe", "notepad.exe C:\\d\\d12-launch.ps1")
CONSOLE = _row(25, "powershell.exe", '"C:\\W\\powershell.exe"')
OTHER = _row(26, "svchost.exe", None)


@WINDOWS
@pytest.mark.parametrize(
    ("rows", "expected"),
    [([], []), ([EDITOR, CONSOLE, OTHER], []), ([D12_PS, D12_ISE, D12_UV, D12_PY, EDITOR, OTHER], [20, 21, 22, 23])],
    ids=["empty", "none", "all"],
)
def test_the_d12_conflicts_on_a_synthetic_table(rows: list[dict[str, object]], expected: list[int]) -> None:
    out = _powershell(
        ("Get-D12Conflicts",),
        _table(rows) + "; " + D12_NAMES,
        "ConvertTo-Json -Compress @(@(Get-D12Conflicts) | ForEach-Object { [int]$_.ProcessId })",
    )
    assert sorted(json.loads(out) or []) == expected


@WINDOWS
@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("powershell.exe -NoProfile -File .\\ops\\windows\\histo-launch.ps1 -Accounts a -Rapport r.json", True),
        ('powershell -NoProfile -File "C:\\un dossier\\ops\\windows\\histo-launch.ps1" -Rapport r.json', True),
        (None, False),
        ('"C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe"', False),
        ("powershell.exe -NoProfile -Command .\\ops\\windows\\histo-launch.ps1", False),
        ("powershell.exe -File .\\ops\\windows\\histo-launch.ps1", False),
        ("powershell.exe -NoProfile -File .\\ops\\windows\\d12-launch.ps1", False),
    ],
)
def test_only_the_runbook_form_is_a_conforming_launch(line: str | None, expected: bool) -> None:
    out = _powershell(
        ("Test-ConformingLaunch",),
        f"$HistoWrapperScript = '{histo.HISTO_WRAPPER_SCRIPT}'",
        f"Test-ConformingLaunch -ligne {_ps(line)} -invocation '&'",
    )
    assert out == str(expected)


@WINDOWS
def test_the_elevation_of_the_wrapper_agrees_with_the_module() -> None:
    assert _powershell(("Test-ElevatedConsole",), "$null = 0", "Test-ElevatedConsole") == str(histo.console_elevated())


@pytest.mark.parametrize(
    ("seconds", "instant", "expected"),
    [
        ("7200", "2026-12-21T20:01:30Z", True),
        ("+7200", "2026-12-21T20:01:30.250Z", True),
        ("-18000", "2026-12-21T20:01:30Z", True),
        ("7200.0", "2026-12-21T20:01:30Z", False),
        ('7200" --x', "2026-12-21T20:01:30Z", False),
        ("7200", "2026-12-21T20:01:30+00:00", False),
        ("7200", "2026-12-21 20:01:30Z", False),
    ],
)
def test_the_wrapper_and_the_module_read_the_same_form_of_offset(seconds: str, instant: str, expected: bool) -> None:
    """Les deux motifs de l'enveloppe sont ceux du module : un défaut se voit avant les 60 s d'attente."""
    patterns: list[str] = re.findall(r"-cnotmatch '\^\(\?:(.*)\)\\z'", _code())
    assert patterns == [histo._OFFSET.pattern, histo._INSTANT.pattern]
    found = all(re.fullmatch(p, text) is not None for p, text in zip(patterns, (seconds, instant), strict=True))
    assert found is expected
