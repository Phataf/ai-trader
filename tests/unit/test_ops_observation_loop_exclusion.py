"""Exclusion mutuelle effective des lectures, côté boucle (corrections avant lancement, point b).

Outre D12 (motif ``D12_EN_COURS``, déjà couvert), la boucle refuse de démarrer un passage, ou s'arrête définitivement
entre deux passages, quand la table des processus montre :

- la lecture de l'historique HISTO-XM : son module Python ``traderia.mt5.histo_launch``, sous n'importe quelle
  image, ou son enveloppe ``histo-launch.ps1`` ; motif ``HISTO_EN_COURS`` ;
- une autre observation : un PowerShell, qui n'est ni elle-même ni l'un de ses enfants, et dont la ligne nomme
  ``observation-launch.ps1`` (lanceur seul, pendant son attente prudentielle, avant tout Python) ou
  ``observation-loop.ps1`` (seconde boucle) ; motif ``OBSERVATION_EN_COURS``.

Les noms se comparent sans tenir compte de la casse. Le lanceur que la boucle a démarré, son propre processus et la
console qui l'a lancée ne comptent jamais. Tables synthétiques du banc : aucun processus réel n'est lu.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.ops_loop_support import LOOP_MODULE, PARENT_CONSOLE_PID, SELF_PID, WINDOWS, Bench, process

pytestmark = pytest.mark.unit

_UNDER = "C:\\Depot\\.venv\\Scripts\\python.exe"

HISTO_PYTHON = process(5500, "python.exe", f'"{_UNDER}" -m traderia.mt5.histo_launch --accounts x', _UNDER)
HISTO_UV = process(5501, "uv.exe", "uv run --no-sync python -m TRADERIA.MT5.HISTO_LAUNCH", "C:\\uv\\uv.exe")
HISTO_WRAPPER = process(
    5502, "powershell.exe", 'powershell.exe -NoProfile -File "C:\\Depot\\ops\\windows\\histo-launch.ps1"'
)
HISTO_WRAPPER_CORE = process(5503, "pwsh.exe", "pwsh.exe -File C:\\Depot\\ops\\windows\\Histo-Launch.ps1")

LAUNCHER_ALONE = process(
    5600, "powershell.exe", 'powershell.exe -NoProfile -File "C:\\Depot\\ops\\windows\\observation-launch.ps1" -R x'
)
SECOND_LOOP = process(5601, "pwsh.exe", "pwsh.exe -File C:\\Depot\\ops\\windows\\Observation-Loop.ps1 -Dossier d")
HISTO_WRAPPER_ISE = process(5504, "powershell_ise.exe", "powershell_ise.exe -File C:\\Depot\\histo-launch.ps1")
UNREADABLE_ISE = process(5602, "powershell_ise.exe", None)


def _both(tmp_path: Path, table: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Au départ (aucun passage) et entre deux passages (un passage, puis arrêt définitif)."""
    at_start = Bench(tmp_path / "depart", tables=[table]).run()
    later = Bench(tmp_path / "ensuite", tables=[[], table]).run()
    return at_start, later


@WINDOWS
@pytest.mark.parametrize(
    "table",
    [[HISTO_PYTHON], [HISTO_UV], [HISTO_WRAPPER], [HISTO_WRAPPER_CORE], [HISTO_WRAPPER_ISE]],
    ids=["module_python", "module_autre_image", "enveloppe", "enveloppe_pwsh", "enveloppe_ise"],
)
def test_a_histo_read_refuses_start_or_stops(tmp_path: Path, table: list[dict[str, Any]]) -> None:
    at_start, later = _both(tmp_path, table)
    assert (at_start["code"], at_start["motif"], at_start["invocations"]) == (2, "HISTO_EN_COURS", 0)
    assert (later["code"], later["motif"], later["invocations"]) == (3, "HISTO_EN_COURS", 1)


@WINDOWS
@pytest.mark.parametrize("table", [[LAUNCHER_ALONE], [SECOND_LOOP]], ids=["lanceur_seul", "seconde_boucle"])
def test_another_observation_refuses_start_or_stops(tmp_path: Path, table: list[dict[str, Any]]) -> None:
    at_start, later = _both(tmp_path, table)
    assert (at_start["code"], at_start["motif"], at_start["invocations"]) == (2, "OBSERVATION_EN_COURS", 0)
    assert (later["code"], later["motif"], later["invocations"]) == (3, "OBSERVATION_EN_COURS", 1)


@WINDOWS
def test_its_own_line_its_console_and_its_launcher_are_never_another_observation(tmp_path: Path) -> None:
    own = process(SELF_PID, "powershell.exe", "powershell.exe -File C:\\Depot\\ops\\windows\\observation-loop.ps1")
    console = process(PARENT_CONSOLE_PID, "powershell.exe", "powershell.exe")
    child = process(7100, "powershell.exe", "powershell.exe -File observation-launch.ps1", parent=SELF_PID)
    assert Bench(tmp_path, tables=[[own, console, child]]).run()["code"] == 0


@WINDOWS
def test_an_unreadable_ise_is_an_unreadable_powershell(tmp_path: Path) -> None:
    result = Bench(tmp_path, tables=[[UNREADABLE_ISE]]).run()
    assert (result["code"], result["motif"], result["invocations"]) == (2, "POWERSHELL_ILLISIBLE", 0)


@WINDOWS
def test_an_unrelated_powershell_line_is_ignored(tmp_path: Path) -> None:
    other = process(5700, "powershell.exe", "powershell.exe -File C:\\Outils\\sauvegarde.ps1")
    assert Bench(tmp_path, tables=[[other]]).run()["code"] == 0


def test_the_read_names_are_module_constants() -> None:
    module = LOOP_MODULE.read_text("utf-8-sig")
    for line in (
        "Set-Variable -Name HISTO_MODULE -Value 'traderia.mt5.histo_launch' -Option Constant",
        "Set-Variable -Name HISTO_WRAPPER_SCRIPT -Value 'histo-launch.ps1' -Option Constant",
        "Set-Variable -Name OBSERVATION_LAUNCH_SCRIPT -Value 'observation-launch.ps1' -Option Constant",
    ):
        assert module.count(line) == 1, line
    for motive in ("'HISTO_EN_COURS'", "'OBSERVATION_EN_COURS'"):
        assert module.count(motive) >= 1, motive
