"""D12 refuse une lecture HISTO-XM en cours et reconnaît PowerShell ISE (corrections avant lancement, point b).

Le module de D12 refuse, juste avant ``initialize`` et juste après, si un processus nomme le module de HISTO-XM ou si un
PowerShell (``powershell.exe``, ``pwsh.exe`` ou ``powershell_ise.exe``) nomme son enveloppe. Les deux noms sont ceux de
la boucle d'observation, lus dans son module : un renommage d'un seul côté ouvrirait un trou.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from traderia.mt5 import d12_launch as d12
from traderia.mt5.process_lines import ProcessLine

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
LOOP_MODULE = ROOT / "ops" / "windows" / "observation-loop.psm1"
OWN_PID = 7000


def _line(pid: int, image: str, line: str | None) -> ProcessLine:
    return ProcessLine(pid=pid, image=f"C:\\Windows\\System32\\{image}", command_line=line)


def _loop_constant(name: str) -> str:
    text = LOOP_MODULE.read_text("utf-8-sig")
    found: list[str] = re.findall(
        rf"^Set-Variable -Name {name} -Value '([^']*)' -Option Constant\r?$", text, re.MULTILINE
    )
    assert len(found) == 1, name
    return found[0]


def test_the_histo_names_have_the_loop_values() -> None:
    assert d12.HISTO_MODULE == "traderia.mt5.histo_launch" == _loop_constant("HISTO_MODULE")
    assert d12.HISTO_WRAPPER_SCRIPT == "histo-launch.ps1" == _loop_constant("HISTO_WRAPPER_SCRIPT")


def test_powershell_ise_is_a_powershell() -> None:
    assert frozenset({"powershell.exe", "pwsh.exe", "powershell_ise.exe"}) == d12.POWERSHELL_IMAGES


HISTO_PY = _line(30, "python.exe", "python -m traderia.mt5.histo_launch --rapport r.json")
HISTO_UV = _line(31, "uv.exe", "uv run --no-sync python -m traderia.mt5.histo_launch")
HISTO_PS = _line(32, "powershell.exe", "powershell.exe -NoProfile -File .\\ops\\windows\\histo-launch.ps1 -X")
HISTO_ISE = _line(33, "powershell_ise.exe", "powershell_ise.exe C:\\depot\\ops\\windows\\histo-launch.ps1")
HISTO_PWSH_UPPER = _line(34, "PWSH.EXE", "PWSH -File X\\HISTO-LAUNCH.PS1")
EDITOR = _line(35, "notepad.exe", "notepad.exe C:\\depot\\ops\\windows\\histo-launch.ps1")
ISE_UNREADABLE = _line(36, "powershell_ise.exe", None)
ISE_LOOP = _line(37, "powershell_ise.exe", "powershell_ise.exe C:\\depot\\ops\\windows\\observation-loop.ps1")
ISE_CONSOLE = _line(38, "powershell_ise.exe", '"C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell_ise.exe"')


@pytest.mark.parametrize(
    ("table", "reasons"),
    [
        ([HISTO_PY], ("HISTO_RUNNING",)),
        ([HISTO_UV], ("HISTO_RUNNING",)),
        ([HISTO_PS], ("HISTO_RUNNING",)),
        ([HISTO_ISE], ("HISTO_RUNNING",)),
        ([HISTO_PWSH_UPPER], ("HISTO_RUNNING",)),
        ([EDITOR], ()),  # l'enveloppe ne compte que dans un PowerShell, comme la boucle et le lanceur
        ([ISE_UNREADABLE], ("POWERSHELL_UNREADABLE",)),
        ([ISE_LOOP], ("OBSERVATION_RUNNING",)),
        ([ISE_CONSOLE], ()),
        ([HISTO_PS, ISE_LOOP, ISE_UNREADABLE], ("HISTO_RUNNING", "OBSERVATION_RUNNING", "POWERSHELL_UNREADABLE")),
        ([_line(OWN_PID, "powershell_ise.exe", None)], ()),  # soi-même n'est jamais compté
    ],
    ids=[
        "module-python",
        "module-uv",
        "enveloppe-powershell",
        "enveloppe-ise",
        "enveloppe-casse",
        "editeur",
        "ise-illisible",
        "ise-boucle",
        "ise-console",
        "trois-motifs",
        "soi-meme",
    ],
)
def test_histo_and_ise_in_the_exclusion_rules(table: list[ProcessLine], reasons: tuple[str, ...]) -> None:
    assert d12.exclusion_reasons(table, OWN_PID) == reasons
