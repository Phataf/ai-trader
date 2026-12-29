"""Enveloppe de la lecture de R (``r-observation-launch.ps1``) : celle de B et de C, à trois différences près.

La comparaison est exacte : le code attendu se déduit de ``account-observation-launch.ps1``, que ses propres essais
prouvent. Différences : aucun paramètre de compte, le module lancé, et donc aucun ``--account-ref``. Son nom contient
celui de l'enveloppe de A : le lanceur de A, la boucle et D12 la reconnaissent sans changement, y compris pendant son
attente, avant tout Python.
"""

from __future__ import annotations

from pathlib import Path
from typing import Final

import pytest

from tests.ops_loop_support import LAUNCHER, WINDOWS, process
from tests.unit.test_ops_account_observation_launch import PARAMETER, _code, _read, _readers, _replace_once
from tests.unit.test_ops_account_observation_launch import WRAPPER as WRAPPER_OF_B_AND_C
from traderia.mt5 import r_symbol_launch
from traderia.mt5.d12_launch import exclusion_reasons
from traderia.mt5.process_lines import ProcessLine

pytestmark = pytest.mark.unit

WRAPPER: Final = LAUNCHER.with_name("r-observation-launch.ps1")
LINE: Final = f'powershell.exe -NoProfile -File "C:\\Depot\\ops\\windows\\{WRAPPER.name}" -Rapport r.json'


def _expected() -> str:
    text = _replace_once(_read(WRAPPER_OF_B_AND_C), PARAMETER, "")
    text = _replace_once(text, "'traderia.mt5.observation_launch'", f"'{r_symbol_launch.__name__}'")
    return _replace_once(text, "    '--account-ref', $Compte, '--accounts', (", "    '--accounts', (")


def test_the_wrapper_is_the_one_of_b_and_c_but_for_three_differences() -> None:
    assert _code(_read(WRAPPER)) == _code(_expected())


def test_the_wrapper_is_stored_with_crlf_and_a_byte_order_mark() -> None:
    raw = WRAPPER.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") and b"\r\n" in raw
    assert b"\n" not in raw.replace(b"\r\n", b"")


def test_the_name_carries_the_one_the_other_reads_look_for() -> None:
    assert LAUNCHER.name in WRAPPER.name
    header = _read(WRAPPER).split("[CmdletBinding()]")[0]
    assert "NE PAS RENOMMER" in header and LAUNCHER.name in header


def test_d12_refuses_beside_the_wrapper() -> None:
    lines = [ProcessLine(image="powershell.exe", pid=5000, command_line=LINE)]
    assert exclusion_reasons(lines, own_pid=1) == ("OBSERVATION_RUNNING",)


@WINDOWS
@pytest.mark.parametrize("script", [LAUNCHER, WRAPPER_OF_B_AND_C, WRAPPER], ids=["a", "b-and-c", "r"])
def test_every_other_wrapper_refuses_beside_it(tmp_path: Path, script: Path) -> None:
    assert _readers(tmp_path, script, [process(5000, "powershell.exe", LINE)]) == [5000]
