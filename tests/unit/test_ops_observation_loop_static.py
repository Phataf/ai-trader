"""Boucle d'observation périodique (OBS-CODE) : preuves statiques sur le texte, valables sur toute plate-forme.

Liste de tests du chantier 5, v5 : C7, C8, C14, C18, C21, C24, C34 (aucune ligne écrite), C36, C38, C39 (constantes),
plus le point b (borne de 240 s) et la garde des sauts sous Windows.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.ops_loop_support import (
    D11_LAUNCHER,
    D11_LAUNCHER_SHA256,
    LAUNCHER,
    LOOP_MODULE,
    LOOP_SCRIPT,
    POWERSHELL,
    ROOT,
    h_obs_1_sha256,
    sha256_file,
)

pytestmark = pytest.mark.unit

SHARED_START = "# --- H-OBS-1 : début du bloc partagé"
SHARED_END = "# --- H-OBS-1 : fin du bloc partagé ---"
RUNBOOK = ROOT / "docs" / "runbook" / "observation-periodique.md"
XM_FACTS = ROOT / "docs" / "runbook" / "xm-facts.md"
NEW_TESTS = (
    ROOT / "tests" / "ops_loop_support.py",
    ROOT / "tests" / "unit" / "test_ops_observation_loop_run.py",
    ROOT / "tests" / "unit" / "test_ops_observation_loop_static.py",
    ROOT / "tests" / "unit" / "test_ops_observation_launch_tolerance.py",
    ROOT / "tests" / "unit" / "test_mt5_observation_launch_repeated.py",
)


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def _code(path: Path) -> str:
    """Le texte sans les lignes de commentaire."""
    return "\n".join(line for line in _text(path).splitlines() if not line.lstrip().startswith("#"))


def _shared_block(path: Path) -> str:
    text = _text(path)
    start = text.index(SHARED_START)
    end = text.index(SHARED_END) + len(SHARED_END)
    assert text.count(SHARED_START) == 1 and text.count(SHARED_END) == 1
    return text[start:end]


def _without_shared_block(path: Path) -> str:
    text = _text(path)
    return text[: text.index(SHARED_START)] + text[text.index(SHARED_END) + len(SHARED_END) :]


def _constant(name: str) -> str:
    lines = [line for line in _text(LOOP_MODULE).splitlines() if line.startswith(f"Set-Variable -Name {name} ")]
    assert len(lines) == 1, name
    match = re.fullmatch(rf"Set-Variable -Name {name} -Value (.+) -Option Constant", lines[0])
    assert match is not None, lines[0]
    return match.group(1)


# --- point b : borne de 240 s, ligne fixe que le chantier 4 relira --------------------------------------------------


def test_the_pass_bound_is_one_fixed_line_of_the_loop_module() -> None:
    lines = _text(LOOP_MODULE).splitlines()
    expected = "Set-Variable -Name OBSERVATION_PASS_BOUND_SECONDS -Value 240 -Option Constant"
    assert lines.count(expected) == 1
    assert ".WaitForExit($OBSERVATION_PASS_BOUND_SECONDS * 1000)" in _code(LOOP_MODULE)


def test_the_launcher_delays_stay_under_the_pass_bound_with_a_margin() -> None:
    code = _code(LAUNCHER)
    wait = int(re.search(r"^\$AttentePrudentielleSecondes = (\d+)$", code, re.M).group(1))  # type: ignore[union-attr]
    delay = int(re.search(r"^\$DelaiSecondes = (\d+)$", code, re.M).group(1))  # type: ignore[union-attr]
    assert (wait, delay) == (60, 120)
    assert wait + delay + 30 <= int(_constant("OBSERVATION_PASS_BOUND_SECONDS"))  # 30 s pour l'arrêt et le démarrage


# --- constantes partagées (C39, archivage, comptes B et C) ----------------------------------------------------------


def test_the_shared_constants_have_the_fiche_values() -> None:
    assert _constant("OBSERVATION_LOOP_SCRIPT") == "'observation-loop.ps1'"
    assert _constant("D12_MODULE") == "'traderia.mt5.d12_launch'"
    assert _constant("D12_WRAPPER_SCRIPT") == "'d12-launch.ps1'"
    assert _constant("OBSERVATION_NAME_PREFIX") == "'obs-a-'"
    assert _constant("OBSERVATION_ARCHIVE_DIR") == "'archives'"
    assert _constant("OBSERVATION_DIR_MAX_ENTRIES") == "5000"
    assert LOOP_SCRIPT.name == "observation-loop.ps1"


# --- réserve 1 : aucune levée par défaut (C14, C18) -----------------------------------------------------------------


def test_the_lift_is_off_by_default_and_has_no_other_way_in() -> None:
    script = _code(LOOP_SCRIPT)
    params = re.search(r"param\((.*?)\)\s*\n", script, re.S)
    assert params is not None
    names = re.findall(r"\$(\w+)", params.group(1))
    assert names == ["Dossier", "Accounts", "Compliance", "PeriodeMinutes"]  # ni option, ni chemin, ni mode de test
    for path in (LOOP_SCRIPT, LOOP_MODULE):
        code = _code(path)
        assert "$env:" not in code and "[Environment]::GetEnvironmentVariable" not in code
    module = _code(LOOP_MODULE)
    assert module.count("lever_regle_d11_pour_api") == 1  # une seule lecture, dans le réglage local
    assert module.count("'-TolererApiServe'") == 1
    option = [line for line in module.splitlines() if "'-TolererApiServe'" in line]
    assert option[0].strip().startswith("if ($leve) {")
    assert "$leve = $false" in module


def test_the_local_files_are_ignored_by_git() -> None:
    assert "config/ops/*.local.json" in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    git = shutil.which("git")
    if git is None:
        pytest.skip("git absent : seule la règle est vérifiée")
    for name in ("observation-loop.local.json", "h-obs-1.local.json"):
        done = subprocess.run(  # noqa: S603 - git du système, chemin constant
            [git, "check-ignore", "-q", f"config/ops/{name}"], cwd=ROOT, check=False
        )
        assert done.returncode == 0, name


def test_the_entry_script_wires_fixed_paths_only() -> None:
    script = _code(LOOP_SCRIPT)
    assert "Join-Path $PSScriptRoot 'observation-launch.ps1'" in script
    assert "Join-Path $PSScriptRoot 'observation-loop.psm1'" in script
    assert "'config\\ops\\observation-loop.local.json'" in script
    assert "'config\\ops\\h-obs-1.local.json'" in script
    assert "-ProcessusPropre $PID" in script and "$MyInvocation.InvocationName" in script
    assert "-ScriptPath $PSCommandPath" in script


# --- réserve 2 et C21 : rien d'autre que le lanceur ; ni MT5, ni Python, ni uv lancés --------------------------------


def test_the_loop_names_neither_metatrader5_nor_python_nor_uv() -> None:
    for path in (LOOP_SCRIPT, LOOP_MODULE):
        code = _code(path)
        for forbidden in ("MetaTrader5", "traderia.control", "traderia.vault", "vault", "keyring", "order_"):
            assert forbidden not in code, (path, forbidden)
    script = _without_shared_block(LOOP_MODULE)
    code = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("#"))
    # « uv » n'apparaît que comme image de processus à ne jamais arrêter (point d), jamais comme commande lancée : seul
    # ce littéral exact, présent une fois, est retiré avant le décompte
    uv_image = "Set-Variable -Name OBSERVATION_UV_IMAGE -Value 'uv.exe' -Option Constant"
    assert code.count(uv_image) == 1
    assert not re.search(r"\buv\b", code.replace(uv_image, ""))
    # « python » n'apparaît que comme image de processus à reconnaître, jamais comme commande lancée ; seul le motif
    # nommé de D11 et de C34, littéral exact entre apostrophes, est retiré avant le décompte (jamais la ligne entière)
    motive = "'AUTRE_PROCESSUS_PYTHON'"
    assert motive in code  # le retrait ne couvre jamais rien en silence
    code = code.replace(motive, "")
    python_lines = [line.strip() for line in code.splitlines() if "python" in line.lower()]
    assert python_lines == ["if (-not ($nom -like 'python*.exe' -or $nom -like 'pythonw*.exe')) { continue }"]


def test_the_only_process_started_is_powershell_running_the_launcher() -> None:
    code = _code(LOOP_MODULE)
    assert code.count("Start-Process") == 1
    assert "Start-Process -FilePath 'powershell.exe' -ArgumentList $liste -NoNewWindow -PassThru" in code
    assert "$liste = @('-NoProfile', '-NonInteractive', '-File'" in code
    for forbidden in ("Invoke-Expression", "iex ", "& $Accounts", "cmd.exe", "Start-Job", "Invoke-Command"):
        assert forbidden not in code


# --- C7, C24 : aucune suppression, aucune reprise automatique --------------------------------------------------------

FORBIDDEN_ACTIONS = (
    "Remove-Item",
    ".Delete(",
    "Stop-Process",
    "Start-Job",
    "Register-ScheduledTask",
    "schtasks",
    "New-Service",
    "sc.exe",
    "nssm",
    "Register-ObjectEvent",
    "System.Timers.Timer",
    "Set-Content",
    "Out-File",
    "Add-Content",
    "WriteAll",
    "AppendAll",
    "New-Item",
    "Copy-Item",
    "Move-Item",
    "Rename-Item",
    "Clear-Content",
    "Bypass",
    "Restart",
)


def test_the_loop_deletes_nothing_and_writes_no_state() -> None:
    # Seul arrêt admis : le défaut du paramètre injecté du point d, littéral exact présent une fois, retiré avant le
    # décompte ; aucun autre Stop-Process, aucune autre action interdite
    stop = "[scriptblock]$Arreter = { param([int]$id) Stop-Process -Id ([int]$id) -Force -ErrorAction Stop }"
    assert _code(LOOP_MODULE).count(stop) == 1
    for path in (LOOP_SCRIPT, LOOP_MODULE):
        code = _code(path).replace(stop, "")
        for word in FORBIDDEN_ACTIONS:
            assert word not in code, (path, word)
    module = _code(LOOP_MODULE)
    assert module.count("[IO.File]::Move(") == 1  # seul déplacement, injecté par défaut, qui n'écrase jamais


def test_no_timer_job_event_or_task() -> None:
    for path in (LOOP_SCRIPT, LOOP_MODULE):
        code = _code(path)
        for word in ("Register-ScheduledTask", "Start-Job", "Register-ObjectEvent", "Timers.Timer", "Register-Engine"):
            assert word not in code


def test_a_stop_has_no_relaunch_path() -> None:
    module = _code(LOOP_MODULE)
    assert "finally" in module
    assert module.count("while") == 0  # la boucle est un « for » borné par le nombre de passages
    assert len(re.findall(r"\bfor \(\$rang = 0; \$rang -lt \$passagesMax; \$rang\+\+\)", module)) == 1


# --- C8 : ni coffre ni base ; le fichier des comptes n'est jamais ouvert ---------------------------------------------


def test_the_loop_reads_neither_the_vault_nor_the_database() -> None:
    module = _code(LOOP_MODULE)
    for word in ("postgres", "psql", "DATABASE", "sqlalchemy", "Get-Content", "Import-Csv", "ConvertFrom-Yaml"):
        assert word.lower() not in module.lower()
    assert module.count("[IO.File]::ReadAllBytes(") == 1  # une seule fonction de lecture, bornée, pour les JSON
    reads = [line for line in module.splitlines() if "Read-SmallJson" in line and "function" not in line]
    assert all("$Accounts" not in line and "$Compliance" not in line for line in reads)


def test_the_only_stream_read_is_the_launcher_fingerprint() -> None:
    module = _code(LOOP_MODULE)
    lowered = module.lower()  # PowerShell ignore la casse des noms de types et de méthodes
    assert lowered.count("::openread(") == 1
    start = module.index("function Get-LauncherFingerprint(")
    end = module.index("\nfunction ", start)
    assert "[IO.File]::OpenRead(" in module[start:end]
    calls = re.findall(r"Get-LauncherFingerprint\s+(\$\w+)", module)
    assert calls and all(argument == "$Lanceur" for argument in calls)
    assert module.count("Get-LauncherFingerprint") == 1 + len(calls)  # la définition, puis ces appels seulement
    for word in ("ReadAllText", "ReadAllLines", "OpenText", "StreamReader", "FileStream"):
        assert word.lower() not in lowered


# --- C34 : aucune ligne de commande écrite ---------------------------------------------------------------------------


def test_no_command_line_is_ever_written() -> None:
    module = _code(LOOP_MODULE)
    for line in module.splitlines():
        if "& $Ecrire" in line:
            assert "CommandLine" not in line and "ExecutablePath" not in line and "$ligne" not in line


# --- C36 : empreinte attendue = celle du lanceur relu ----------------------------------------------------------------


def test_the_expected_fingerprint_is_the_reviewed_one() -> None:
    match = re.search(r"^\$EmpreinteLanceur = '([0-9a-f]{64})'$", _code(LOOP_SCRIPT), re.M)
    assert match is not None
    assert match.group(1) == sha256_file(LAUNCHER)
    assert match.group(1) != D11_LAUNCHER_SHA256  # le lanceur relu n'est plus celui de D11 (option K1)


def test_the_h_obs_1_block_is_identical_in_the_launcher_and_the_loop() -> None:
    assert _shared_block(LAUNCHER) == _shared_block(LOOP_MODULE)
    block = _shared_block(LAUNCHER)
    assert "NON VÉRIFIÉE" in block and "xm-facts" in block
    assert "Start-Process" not in block and "Invoke-" not in block and "Write-" not in block  # rien ne s'exécute


def test_the_runbook_gives_the_h_obs_1_fingerprint_and_the_launch_rules() -> None:
    runbook = RUNBOOK.read_text(encoding="utf-8")
    assert f"forme_sha256 attendue : `{h_obs_1_sha256()}`" in runbook
    assert "powershell.exe -NoProfile -File" in runbook
    for phrase in (
        "console Windows PowerShell 5.1 ordinaire",
        "D12",
        "Ctrl+C",
        "publication en cours",
        "anomalie : issue absente",
    ):
        assert phrase in runbook, phrase
    facts = XM_FACTS.read_text(encoding="utf-8")
    assert "H-OBS-1" in facts and "non vérifiée" in facts


# --- stockage des fichiers PowerShell --------------------------------------------------------------------------------


@pytest.mark.parametrize("path", [LOOP_SCRIPT, LOOP_MODULE], ids=["ps1", "psm1"])
def test_the_loop_files_are_stored_with_crlf_and_a_byte_order_mark(path: Path) -> None:
    raw = path.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in raw and b"\n" not in raw.replace(b"\r\n", b"")


def test_the_module_keeps_crlf_through_git() -> None:
    lines = (ROOT / ".gitattributes").read_text(encoding="utf-8").splitlines()
    assert "*.psm1 text eol=crlf" in lines and "*.ps1 text eol=crlf" in lines


def test_the_d11_fixture_is_the_launcher_executed_for_d11() -> None:
    assert sha256_file(D11_LAUNCHER) == D11_LAUNCHER_SHA256


# --- C21, C38 : les tests ne lancent que powershell.exe, jamais uv, l'API ni MT5 --------------------------------------


def test_powershell_tests_cannot_be_skipped_on_windows() -> None:
    if sys.platform == "win32":
        assert POWERSHELL is not None  # sous Windows, un saut silencieux des tests de la boucle est impossible


def test_no_test_runs_api_serve_uv_or_mt5() -> None:
    for path in NEW_TESTS:
        text = path.read_text(encoding="utf-8")
        # chaînes coupées : ce fichier se lit lui-même et ne doit pas se trouver en défaut sur ses propres littéraux
        assert "import " + "MetaTrader5" not in text and "Pop" + "en(" not in text
        for call in re.findall(r"subprocess\.run\(.*?\n\s*\[([^\]]*)", text, re.S):
            first = call.split(",")[0].strip()
            assert first in {"POWERSHELL", "git", '"cmd.exe"'}, (path, first)
