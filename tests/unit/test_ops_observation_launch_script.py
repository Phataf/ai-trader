"""Interruption externe du lanceur à paliers (N3, V25) : preuves statiques, rien n'est exécuté.

Le script ``ops/windows/observation-launch.ps1`` suit exactement ``terminal-diagnosis.ps1`` : lancement unique par
``uv run --no-sync`` avec ``--accounts`` et ``--compliance``, 120 s au plus, puis arrêt des seuls descendants Python du
lanceur nés après le lancement, jamais ``terminal64.exe`` ; issue écrite à côté du JSON ; aucune relance. Un test
prouve aussi que la somme des délais bornés du lanceur reste sous 120 s. Ce que ces tests ne prouvent pas : le
comportement réel de l'interruption.
"""

from __future__ import annotations

import inspect
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.fake_broker_support import START
from tests.unit.test_mt5_observation import Bench, Machine, config_a
from traderia.core.ports import FixedClock
from traderia.mt5.adapter import DEFAULT_TIMEOUT_MS
from traderia.mt5.host import INTERNAL_SERVER_PORTS, port_listening
from traderia.mt5.observation import Observation

pytestmark = pytest.mark.unit

SCRIPT = Path(__file__).resolve().parents[2] / "ops" / "windows" / "observation-launch.ps1"
BUDGET_SECONDS = 120


def _text() -> str:
    return SCRIPT.read_text(encoding="utf-8-sig")


def _code() -> str:
    """Le script sans ses commentaires de ligne."""
    return "\n".join(line for line in _text().splitlines() if not line.lstrip().startswith("#"))


def test_the_script_launches_the_observation_once_through_uv_without_sync() -> None:
    code = _code()
    assert code.count("Start-Process") == 1
    assert "'run', '--no-sync', 'python', '-m', 'traderia.mt5.observation_launch'," in code
    assert "'--accounts', ('\"' + $Accounts + '\"'), '--compliance', ('\"' + $Compliance + '\"')" in code
    for name in ("Accounts", "Compliance", "Rapport"):
        assert re.search(rf"\[Parameter\(Mandatory = \$true\)\]\s*\[string\]\${name}", code), name


def test_the_script_waits_120_seconds_at_most() -> None:
    code = _code()
    assert f"$DelaiSecondes = {BUDGET_SECONDS}" in code
    assert "WaitForExit($DelaiSecondes * 1000)" in code


def test_the_script_never_stops_the_terminal() -> None:
    code = _code()
    assert code.count("Stop-Process") == 1
    assert "Stop-Process -Id ([int]$cible.ProcessId)" in code
    assert "$ImageTerminal = 'terminal64.exe'" in code
    assert code.count("-ieq $ImageTerminal) { continue }") == 2  # exclu à la recherche et encore avant l'arrêt
    for forbidden in ("Stop-Process -Name", "taskkill", "Kill(", ".Kill"):
        assert forbidden not in code


def test_only_descendants_of_the_launcher_born_after_the_launch_are_stopped() -> None:
    code = _code()
    assert "Get-ObservationProcesses -lanceur $lanceur.Id -depuis $depuis" in code
    assert "$enfant.ParentProcessId -ne $parent" in code
    assert "$enfant.CreationDate -lt $depuis" in code


def test_the_script_writes_the_outcome_next_to_the_json_and_never_overwrites() -> None:
    code = _code()
    assert "[IO.Path]::ChangeExtension($Rapport, '.issue.json')" in code
    assert "issue       = 'terminé'" in code
    assert "code_sortie = $lanceur.ExitCode" in code
    assert "issue             = 'interrompu'" in code
    assert "Test-Path -LiteralPath $fichier" in code
    assert "Remove-Item" not in code


def test_the_script_relaunches_nothing_reads_no_secret_and_bypasses_nothing() -> None:
    code = _code()
    for forbidden in ("Restart", "Invoke-Expression", "iex ", "vault", "keyring", "password", "Bypass"):
        assert forbidden.lower() not in code.lower()
    assert "Bypass" not in _text()
    assert "while" not in code.split("$debut = ")[1]  # aucune boucle après le lancement


def test_the_script_is_stored_with_crlf_and_a_byte_order_mark() -> None:
    raw = SCRIPT.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    assert b"\r\n" in raw
    assert b"\n" not in raw.replace(b"\r\n", b"")


class CountingMachine(Machine):
    probes: int = 0

    def open_ports(self) -> tuple[int, ...]:
        self.probes += 1
        return super().open_ports()


def test_the_sum_of_the_bounded_delays_of_the_launcher_stays_under_120_seconds() -> None:
    """Pire cas des attentes bornées du lanceur : rattachement (60 s), chaque sonde de port à son délai, attentes du
    limiteur. Un appel au terminal qui ne rend pas la main n'est borné que par le script."""
    bench = Bench()
    machine = CountingMachine()
    launcher = Observation(
        bench.spy, config_a(), bench.limiter, machine=machine, clock=FixedClock(START), history_baseline=False
    )
    launcher.open()
    launcher.close()
    probe_seconds = inspect.signature(port_listening).parameters["timeout_seconds"].default
    ports = machine.probes * len(INTERNAL_SERVER_PORTS) * probe_seconds
    total = DEFAULT_TIMEOUT_MS / 1000 + ports + sum(bench.time.sleeps)
    assert machine.probes == 2
    assert DEFAULT_TIMEOUT_MS == 60_000
    assert total < BUDGET_SECONDS


@pytest.mark.skipif(sys.platform != "win32" or shutil.which("powershell.exe") is None, reason="PowerShell Windows")
def test_powershell_parses_the_script_without_error() -> None:
    """Analyse syntaxique seulement : ``Parser.ParseFile`` n'exécute rien."""
    command = (
        "$t = $null; $e = $null; "
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{SCRIPT}', [ref]$t, [ref]$e); "
        "'errors=' + $e.Count"
    )
    done = subprocess.run(  # noqa: S603 - PowerShell du système, commande constante d'analyse
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command],  # noqa: S607
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "errors=0"
