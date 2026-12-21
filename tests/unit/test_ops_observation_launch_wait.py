"""Période prudentielle de D4-bis dans le script D11 (``ops/windows/observation-launch.ps1``).

Avant de lancer le lanceur, le script refuse sans rien démarrer si un autre processus Python du projet tourne ; il
attend 60 s, vérifie de nouveau, puis lance, toujours borné à 120 s. L'attente est écrite dans l'issue, quelle qu'elle
soit. Un processus Python « du projet » : sa ligne de commande nomme ``traderia``, ou son exécutable est sous la racine
du dépôt ; un processus Python illisible compte aussi (prudence). Le lanceur Python ne change pas.

Preuves statiques, plus, sous Windows, la fonction de détection extraite du script et appelée seule contre de vrais
processus Python sans effet (ils dorment) : rien n'est lancé contre un terminal.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

SCRIPT = Path(__file__).resolve().parents[2] / "ops" / "windows" / "observation-launch.ps1"
WAIT_SECONDS = 60
CHECK = "Get-ProjectPythonProcesses"
WINDOWS = pytest.mark.skipif(
    sys.platform != "win32" or shutil.which("powershell.exe") is None, reason="PowerShell Windows"
)


def _code() -> str:
    text = SCRIPT.read_text(encoding="utf-8-sig")
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def _launch_index(code: str) -> int:
    return code.index("Start-Process")


def _calls(code: str) -> list[int]:
    """Appels de la vérification (hors de sa définition)."""
    definition = code.index(f"function {CHECK}")
    return [i for i in _find_all(code, CHECK) if i != definition + len("function ")]


def _find_all(text: str, needle: str) -> list[int]:
    found, start = [], 0
    while (i := text.find(needle, start)) != -1:
        found.append(i)
        start = i + 1
    return found


def test_the_script_checks_twice_around_a_60_second_wait_before_the_only_launch() -> None:
    code = _code()
    assert f"$AttentePrudentielleSecondes = {WAIT_SECONDS}" in code
    sleep = code.index("Start-Sleep -Seconds $AttentePrudentielleSecondes")
    first, second = _calls(code)
    assert first < sleep < second < _launch_index(code)
    assert code.count("Start-Sleep") == 1
    assert code.count("Start-Process") == 1


def test_a_project_python_process_refuses_without_starting_anything() -> None:
    code = _code()
    before_launch = code[: _launch_index(code)]
    assert before_launch.count("Write-Refusal") == 3  # définition, puis un refus par vérification
    refusal = code[code.index("function Write-Refusal") :]
    refusal = refusal[: refusal.index("\n}") + 2]
    assert "issue                  = 'refusé'" in refusal
    assert "motif                  = 'AUTRE_PROCESSUS_PYTHON'" in refusal
    assert "exit 2" in refusal
    assert "Start-Process" not in refusal and "Stop-Process" not in refusal  # refuser n'arrête ni ne lance rien


def test_the_wait_is_written_in_every_outcome() -> None:
    code = _code()
    # refusé (Python), refusé (autre lecture, point b), terminé, interrompu
    assert code.count("attente_prudentielle_s = $AttentePrudentielleSecondes") == 4
    assert code.count("debut_attente_utc") == 4
    assert code.count("fin_attente_utc") == 4


def test_the_launch_stays_bounded_at_120_seconds() -> None:
    code = _code()
    assert "$DelaiSecondes = 120" in code
    assert "WaitForExit($DelaiSecondes * 1000)" in code
    assert code.index("$debut = ") > code.index("Start-Sleep")  # le délai de 120 s court depuis le lancement


def test_a_project_process_is_named_by_traderia_or_by_the_repository_root_and_unreadable_counts() -> None:
    code = _code()
    check = code[code.index(f"function {CHECK}") :]
    check = check[: check.index("\n}") + 2]
    assert "-like 'python*.exe'" in check and "-like 'pythonw*.exe'" in check
    assert "-like '*traderia*'" in check
    assert "$prefixe = $Racine.TrimEnd('\\') + '\\'" in check  # dossier entier, jamais un voisin au même début
    assert ".StartsWith($prefixe, [StringComparison]::OrdinalIgnoreCase)" in check
    assert "$null -eq $processus.CommandLine -and $null -eq $processus.ExecutablePath" in check
    assert "$PID" in check  # jamais soi-même


def test_the_refusal_names_processes_by_pid_and_image_only() -> None:
    code = _code()
    refusal = code[code.index("function Write-Refusal") :]
    refusal = refusal[: refusal.index("\n}") + 2]
    assert "pid = [int]$p.ProcessId; image = [string]$p.Name" in refusal
    assert "CommandLine" not in refusal and "ExecutablePath" not in refusal  # aucune ligne de commande écrite


@contextmanager
def _sleeping_python(*marker: str) -> Iterator[int]:
    """Un vrai processus Python qui dort, sans rien importer du projet."""
    child = subprocess.Popen(  # noqa: S603 - interpréteur du test, commande constante
        [sys.executable, "-c", "import time; time.sleep(60)", *marker]
    )
    try:
        yield child.pid
    finally:
        child.kill()
        child.wait(timeout=10)


def _detected(root: Path) -> set[int]:
    """Extrait la fonction de détection du script et l'appelle seule (rien d'autre du script ne s'exécute)."""
    command = (
        "$t = $null; $e = $null; "
        f"$ast = [System.Management.Automation.Language.Parser]::ParseFile('{SCRIPT}', [ref]$t, [ref]$e); "
        f"$f = $ast.Find({{ param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] "
        f"-and $n.Name -eq '{CHECK}' }}, $true); "
        f"$Racine = '{root}'; "
        ". ([scriptblock]::Create($f.Extent.Text)); "
        f"@({CHECK}) | ForEach-Object {{ [int]$_.ProcessId }}"
    )
    done = subprocess.run(  # noqa: S603 - PowerShell du système, extraction d'une fonction de lecture
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return {int(line) for line in done.stdout.split() if line.strip()}


@WINDOWS
def test_a_python_process_that_names_traderia_is_found() -> None:
    with tempfile.TemporaryDirectory() as root, _sleeping_python("traderia-probe") as pid:
        assert pid in _detected(Path(root))


@WINDOWS
def test_a_python_process_running_from_the_repository_is_found() -> None:
    with _sleeping_python() as pid:
        assert pid in _detected(Path(sys.executable).resolve().parents[2])  # .venv\Scripts\python.exe


@WINDOWS
def test_an_unrelated_python_process_is_not_found() -> None:
    with tempfile.TemporaryDirectory() as root, _sleeping_python("unrelated-probe") as pid:
        assert pid not in _detected(Path(root))
