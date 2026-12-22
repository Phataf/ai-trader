"""Enveloppe de l'observation de B et de C (``ops/windows/account-observation-launch.ps1``) : l'enveloppe de A, à une
liste fermée de différences près.

La comparaison est exacte : le code attendu se déduit de ``observation-launch.ps1``, que ses propres tests prouvent.
Différences : ``-Compte`` obligatoire et limité à B et C, passé au lanceur par ``--account-ref`` ; aucune tolérance
d'une API en marche. Le nom de l'enveloppe contient celui de l'enveloppe de A : le lanceur de A, la boucle et D12 la
reconnaissent sans changement, y compris pendant son attente, avant tout Python.

Aucune lecture : les seuls lancements visent une copie dans un dossier temporaire, avec un fichier de comptes absent,
et s'arrêtent avant la table des processus.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Final

import pytest

from tests.ops_loop_support import LAUNCHER, WINDOWS, Bench, process, run_powershell
from traderia.mt5.d12_launch import exclusion_reasons
from traderia.mt5.process_lines import ProcessLine

pytestmark = pytest.mark.unit

WRAPPER: Final = LAUNCHER.with_name("account-observation-launch.ps1")
LINE: Final = f'powershell.exe -NoProfile -File "C:\\Depot\\ops\\windows\\{WRAPPER.name}" -Compte xm-demo-b'
SELF: Final = 8000
PARENT: Final = 7990
PARAMETER: Final = (
    "    [Parameter(Mandatory = $true)]\n"
    "    [ValidateSet('xm-demo-b', 'xm-demo-c', IgnoreCase = $false)]\n"
    "    [string]$Compte,\n"
)


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")


def _code(text: str) -> list[str]:
    return [line for line in text.split("\n") if line.strip() and not line.lstrip().startswith("#")]


def _replace_once(text: str, old: str, new: str) -> str:
    assert text.count(old) == 1, old
    return text.replace(old, new)


def _expected() -> str:
    """L'enveloppe de A, transformée par les seules différences admises."""
    text = _read(LAUNCHER)
    start, end = text.index("# --- H-OBS-1 : début"), text.index("# --- H-OBS-1 : fin")
    text = text[:start] + text[end:]
    text = _replace_once(text, "param(\n", "param(\n" + PARAMETER)
    text = _replace_once(text, "    [string]$Rapport,\n    [switch]$TolererApiServe\n", "    [string]$Rapport\n")
    text, removed = re.subn(r"^if \(\$TolererApiServe\) .*\n", "", text, flags=re.MULTILINE)
    assert removed == 2
    return _replace_once(text, "    '--accounts', (", "    '--account-ref', $Compte, '--accounts', (")


def test_the_wrapper_is_the_one_of_a_but_for_the_closed_differences() -> None:
    assert _code(_read(WRAPPER)) == _code(_expected())


def test_no_running_api_is_ever_tolerated() -> None:
    text = _read(WRAPPER)
    for word in ("TolererApiServe", "FormeApiServe", "Select-ApiServeNonToleres"):
        assert word not in "\n".join(_code(text))


def test_the_wrapper_is_stored_with_crlf_and_a_byte_order_mark() -> None:
    raw = WRAPPER.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") and b"\r\n" in raw
    assert b"\n" not in raw.replace(b"\r\n", b"")


# --- reconnue par les autres lectures, sans les changer ---------------------------------------------------------------


def _readers(tmp_path: Path, script: Path, table: list[dict[str, Any]]) -> list[int]:
    """PID retenus par ``Get-OtherReaders``, extraite du script donné, sur une table synthétique."""
    match = re.search(r"^function Get-OtherReaders\b.*?^\}$", _read(script), re.MULTILINE | re.DOTALL)
    assert match is not None
    data = tmp_path / "table.json"
    data.write_text(json.dumps(table), encoding="utf-8")
    out = run_powershell(
        "Set-StrictMode -Version Latest\n$ErrorActionPreference = 'Stop'\n"
        + match.group(0)
        + f"\n$lu = Get-Content -LiteralPath '{data}' -Raw -Encoding UTF8 | ConvertFrom-Json\n$table = @($lu)\n"
        + f"$r = @(Get-OtherReaders -tous $table -soi {SELF} -parent {PARENT})\n"
        + "Write-Output ('PIDS=' + ((@($r | ForEach-Object { [int]$_.ProcessId })) -join ','))\n",
        tmp_path,
    )
    assert out.returncode == 0, out.stderr
    found = next(line for line in out.stdout.splitlines() if line.startswith("PIDS="))
    return [int(pid) for pid in found[5:].split(",") if pid]


def test_the_name_carries_the_one_the_other_reads_look_for() -> None:
    """Un renommage rendrait l'enveloppe invisible au lanceur de A et à la boucle pendant son attente."""
    assert LAUNCHER.name in WRAPPER.name
    header = _read(WRAPPER).split("[CmdletBinding()]")[0]
    assert "NE PAS RENOMMER" in header and LAUNCHER.name in header


@WINDOWS
def test_the_launcher_of_a_refuses_beside_the_wrapper(tmp_path: Path) -> None:
    assert _readers(tmp_path, LAUNCHER, [process(5000, "powershell.exe", LINE)]) == [5000]


@WINDOWS
@pytest.mark.parametrize("console", ["powershell.exe", '"C:\\Program Files\\PowerShell\\7\\pwsh.exe" -NoLogo'])
def test_the_wrapper_never_refuses_itself_nor_the_console_that_started_it(tmp_path: Path, console: str) -> None:
    table = [process(SELF, "powershell.exe", LINE, parent=PARENT), process(PARENT, "powershell.exe", console, parent=1)]
    assert _readers(tmp_path, WRAPPER, table) == []


@WINDOWS
def test_a_parent_that_names_a_read_is_refused_as_for_a(tmp_path: Path) -> None:
    """Règle de A, gardée : un PowerShell qui lance l'enveloppe dans un second PowerShell et la nomme est retenu."""
    table = [process(SELF, "powershell.exe", LINE, parent=PARENT), process(PARENT, "powershell.exe", LINE, parent=1)]
    assert _readers(tmp_path, WRAPPER, table) == [PARENT]


@WINDOWS
def test_a_second_wrapper_is_refused(tmp_path: Path) -> None:
    table = [process(SELF, "powershell.exe", LINE), process(5000, "powershell.exe", LINE.replace("demo-b", "demo-c"))]
    assert _readers(tmp_path, WRAPPER, table) == [5000]


@WINDOWS
def test_the_loop_refuses_to_start_or_stops_beside_the_wrapper(tmp_path: Path) -> None:
    table: list[dict[str, Any]] = [process(5000, "powershell.exe", LINE)]
    at_start = Bench(tmp_path / "depart", tables=[table]).run()
    later = Bench(tmp_path / "ensuite", tables=[[], table]).run()
    assert (at_start["code"], at_start["motif"], at_start["invocations"]) == (2, "OBSERVATION_EN_COURS", 0)
    assert (later["code"], later["motif"], later["invocations"]) == (3, "OBSERVATION_EN_COURS", 1)


def test_d12_refuses_beside_the_wrapper() -> None:
    lines = [ProcessLine(image="powershell.exe", pid=5000, command_line=LINE)]
    assert exclusion_reasons(lines, own_pid=1) == ("OBSERVATION_RUNNING",)


# --- paramètres, sur une copie hors du dépôt --------------------------------------------------------------------------


def _start(tmp_path: Path, account: str, report: str = "rapport.txt") -> subprocess.CompletedProcess[str]:
    """La copie n'a ni projet ni comptes ; un rapport qui n'est pas un .json l'arrête avant la table des processus."""
    copy = tmp_path / "ops" / "windows" / WRAPPER.name
    copy.parent.mkdir(parents=True)
    shutil.copyfile(WRAPPER, copy)
    return run_powershell(
        # sans « Stop », un paramètre refusé s'affiche mais laisse le code 0 au script du banc
        f"$ErrorActionPreference = 'Stop'\n& '{copy}' -Compte '{account}' -Accounts 'absent.yaml' "
        f"-Compliance 'absent.yaml' -Rapport '{tmp_path / report}'\n",
        tmp_path,
    )


@WINDOWS
@pytest.mark.parametrize("account", ["xm-demo-b", "xm-demo-c"])
def test_b_and_c_pass_the_parameter_check(tmp_path: Path, account: str) -> None:
    done = _start(tmp_path, account)
    assert done.returncode != 0 and "fichier .json" in done.stderr + done.stdout


@WINDOWS
@pytest.mark.parametrize("account", ["xm-demo-a", "xm-demo-r", "xm-demo-lab", "XM-DEMO-B", "xm-demo-b.", ""])
def test_any_other_account_is_refused_at_the_parameter(tmp_path: Path, account: str) -> None:
    done = _start(tmp_path, account)
    shown = done.stderr + done.stdout
    assert done.returncode != 0 and "Compte" in shown and "fichier .json" not in shown


@WINDOWS
def test_an_existing_report_is_never_overwritten(tmp_path: Path) -> None:
    kept = tmp_path / "rapport.json"
    kept.write_text("ancien", encoding="utf-8")
    done = _start(tmp_path, "xm-demo-b", "rapport.json")
    assert done.returncode != 0 and kept.read_text(encoding="utf-8") == "ancien"
    assert not (tmp_path / "rapport.issue.json").exists()
