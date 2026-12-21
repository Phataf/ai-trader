"""Exclusion mutuelle D12 et boucle d'observation (fiche D12 v1.4, § 7 bis ; C39) : les trois noms partagés.

Chaque côté reconnaît l'autre par un nom écrit en dur. Ce test lit le module de la boucle et l'enveloppe de D12, et
exige les mêmes valeurs que les constantes du module D12 : un renommage d'un seul côté ouvrirait un trou.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from traderia.mt5 import d12_launch as d12

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
LOOP_MODULE = ROOT / "ops" / "windows" / "observation-loop.psm1"
WRAPPER = ROOT / "ops" / "windows" / "d12-launch.ps1"


def _loop_constant(name: str) -> str:
    text = LOOP_MODULE.read_text("utf-8-sig")
    found: list[str] = re.findall(
        rf"^Set-Variable -Name {name} -Value '([^']*)' -Option Constant\r?$", text, re.MULTILINE
    )
    assert len(found) == 1, name
    return found[0]


def _wrapper_variable(name: str) -> str:
    text = WRAPPER.read_text("utf-8-sig")
    found: list[str] = re.findall(rf"^\${name} = '([^']*)'\r?$", text, re.MULTILINE)
    assert len(found) == 1, name
    return found[0]


@pytest.mark.parametrize(
    ("loop_name", "wrapper_name", "expected"),
    [
        ("D12_MODULE", "D12Module", d12.D12_MODULE),
        ("D12_WRAPPER_SCRIPT", "D12WrapperScript", d12.D12_WRAPPER_SCRIPT),
        ("OBSERVATION_LOOP_SCRIPT", "ObservationLoopScript", d12.OBSERVATION_LOOP_SCRIPT),
    ],
    ids=["module", "enveloppe", "boucle"],
)
def test_the_loop_the_wrapper_and_d12_share_the_same_names(loop_name: str, wrapper_name: str, expected: str) -> None:
    assert _loop_constant(loop_name) == expected
    assert _wrapper_variable(wrapper_name) == expected


def test_the_shared_names_are_the_files_and_the_module_that_exist() -> None:
    assert (ROOT / "ops" / "windows" / d12.D12_WRAPPER_SCRIPT).is_file()
    assert (ROOT / "ops" / "windows" / d12.OBSERVATION_LOOP_SCRIPT).is_file()
    assert (ROOT / "src" / Path(*d12.D12_MODULE.split("."))).with_suffix(".py").is_file()
