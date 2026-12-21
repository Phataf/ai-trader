"""Bancs PowerShell : un PID fictif d'une table synthétique ne peut pas faire disparaître une ligne en silence.

Les fonctions extraites des lanceurs s'écartent elles-mêmes (``-eq $PID``). Si Windows donne au PowerShell du banc un
PID de la table (5200, par exemple), la ligne fictive disparaît et le banc lit une liste vide, code 0. La fausse table
le détecte, et le banc relance un nouveau processus ; aucun autre échec n'est rejoué. La collision est forcée ici :
la table prend le ``$PID`` du processus lui-même.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.ops_loop_support import (
    FAKE_ROOT,
    LAUNCHER,
    PID_ATTEMPTS,
    PID_TAKEN_EXIT,
    PID_TAKEN_MARK,
    WINDOWS,
    fake_cim_instance,
    ps_quote,
    run_powershell,
)
from tests.unit.test_ops_d12_launch_script import _powershell
from tests.unit.test_ops_observation_launch_tolerance import CHECK, _functions

pytestmark = pytest.mark.unit

_PYTHON = f"{FAKE_ROOT}\\.venv\\Scripts\\python.exe"
_LINE = f'"{_PYTHON}" -m pytest -q'
# Une ligne « pytest » du projet, au PID ``$fictif`` choisi par le banc (la détection doit la retenir).
_ROW = (
    "[pscustomobject]@{ ProcessId = $fictif; ParentProcessId = 6990; Name = 'python.exe'; "
    f"CommandLine = {ps_quote(_LINE)}; ExecutablePath = {ps_quote(_PYTHON)} }}"
)


def _detection(choose_pid: str) -> str:
    """Le script d'un banc réel : la fausse table, la détection extraite du lanceur, les PID retenus."""
    return (
        "$ErrorActionPreference = 'Stop'\nSet-StrictMode -Version Latest\n"
        + choose_pid
        + "\n"
        + fake_cim_instance(_ROW, "[string]$ClassName")
        + "\n"
        + _functions(LAUNCHER, CHECK)
        + f"\n$Racine = {ps_quote(FAKE_ROOT)}\n. ([scriptblock]::Create($code))\n"
        + "'PIDS ' + (@(Get-ProjectPythonProcesses | ForEach-Object { [int]$_.ProcessId }) -join ',')\n"
    )


def _note(marks: Path, value: str) -> str:
    """Une ligne PowerShell qui ajoute ``value`` au fichier : sans applet chargée à la demande (pwsh 7 en CI)."""
    return f'[IO.File]::AppendAllText({ps_quote(str(marks))}, "$({value})`n")'


def _noted(marks: Path) -> list[str]:
    return marks.read_text(encoding="utf-8-sig").split() if marks.exists() else []


@WINDOWS
def test_a_table_pid_taken_by_the_bench_process_is_replayed_with_a_new_process(tmp_path: Path) -> None:
    """Premier processus : la table porte son propre PID ; le second a ``$PID + 1``, jamais le sien, et la ligne est
    retenue. Le script écrit le PID choisi à chaque essai."""
    marks = tmp_path / "essais.txt"
    choose = (
        f"if ([IO.File]::Exists({ps_quote(str(marks))})) {{ $fictif = $PID + 1 }} else {{ $fictif = $PID }}\n"
        + _note(marks, "$fictif")
    )
    done = run_powershell(_detection(choose), tmp_path)
    assert done.returncode == 0, done.stderr
    chosen = _noted(marks)
    assert len(chosen) == 2
    assert f"PIDS {chosen[-1]}" in done.stdout.splitlines()


@WINDOWS
def test_a_collision_on_every_attempt_fails_with_a_named_reason(tmp_path: Path) -> None:
    marks = tmp_path / "essais.txt"
    choose = "$fictif = $PID\n" + _note(marks, "$fictif")
    with pytest.raises(pytest.fail.Exception, match=PID_TAKEN_MARK):
        run_powershell(_detection(choose), tmp_path)
    assert len(_noted(marks)) == PID_ATTEMPTS


@WINDOWS
@pytest.mark.parametrize(
    ("ending", "code"),
    [("exit 1", 1), (f"exit {PID_TAKEN_EXIT}", PID_TAKEN_EXIT), (f"'{PID_TAKEN_MARK}'", 0)],
    ids=["autre_code", "meme_code_sans_marque", "marque_sans_le_code"],
)
def test_any_other_ending_is_not_replayed(tmp_path: Path, ending: str, code: int) -> None:
    marks = tmp_path / "essais.txt"
    done = run_powershell(f"{_note(marks, '$PID')}\n{ending}\n", tmp_path)
    assert done.returncode == code
    assert len(_noted(marks)) == 1


@WINDOWS
def test_the_d12_bench_in_command_mode_names_a_persistent_collision() -> None:
    """Le banc D12 passe par ``-Command`` : le code et la marque y sortent aussi."""
    row = "[pscustomobject]@{ ProcessId = $PID; Name = 'powershell.exe'; CommandLine = $null }"
    prelude = fake_cim_instance(row) + "; $ObservationLoopScript = 'a'; $ObservationLaunchScript = 'b'"
    with pytest.raises(pytest.fail.Exception, match=PID_TAKEN_MARK):
        _powershell(("Get-ObservationConflicts",), prelude, "@(Get-ObservationConflicts).Count")
