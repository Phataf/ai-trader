"""H-OBS-1, espacement relevé le 23/12 : la ligne de l'interpréteur de base porte deux espaces après son exécutable,
celle du venv un seul. Aucun espace n'est normalisé : toute autre largeur est refusée, dans le lanceur comme dans la
boucle.

Les lignes sont écrites ici en clair, sans la table du banc partagé : la largeur attendue ne dépend d'aucun support.
Tables synthétiques seulement, aucun processus réel n'est lancé. Les tests « guard » protègent des refus qui existaient
déjà.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest

from tests.ops_loop_support import FAKE_ROOT, LAUNCHER, LOOP_MODULE, WINDOWS, process
from tests.unit.test_ops_observation_launch_tolerance import _launcher_decision, _loop_motive

pytestmark = pytest.mark.unit

_VENV_EXE = f"{FAKE_ROOT}\\.venv\\Scripts\\python.exe"
_BASE_EXE = "C:\\Python\\cpython-3.13\\python.exe"
_ARGUMENTS = f'"{FAKE_ROOT}\\.venv\\Scripts\\traderia.exe" api serve'
_TEMPLATE_ARGUMENTS = '"{racine}\\.venv\\Scripts\\traderia.exe" api serve'


def _table(venv_spaces: int, base_spaces: int) -> list[dict[str, Any]]:
    venv = f'"{_VENV_EXE}"' + " " * venv_spaces + _ARGUMENTS
    base = f'"{_BASE_EXE}"' + " " * base_spaces + _ARGUMENTS
    return [
        process(5100, "python.exe", venv, _VENV_EXE, parent=5090),
        process(5101, "python.exe", base, _BASE_EXE, parent=5100),
    ]


@pytest.mark.parametrize("path", [LAUNCHER, LOOP_MODULE], ids=["lanceur", "boucle"])
def test_the_form_writes_one_space_for_the_venv_and_two_for_the_base(path: Path) -> None:
    lines = re.findall(r"^\s*ligne\s*=\s*'(.*)'$", path.read_text(encoding="utf-8-sig"), re.M)
    assert lines == ['"{executable}" ' + _TEMPLATE_ARGUMENTS, '"{executable}"  ' + _TEMPLATE_ARGUMENTS]


@WINDOWS
def test_the_observed_spacing_is_tolerated_by_the_launcher_and_the_loop(tmp_path: Path) -> None:
    table = _table(venv_spaces=1, base_spaces=2)
    assert _launcher_decision(LAUNCHER, table, tolerate=True, tmp_path=tmp_path) == []
    assert _loop_motive(table, True, tmp_path) is None


@WINDOWS
def test_a_single_space_after_the_base_interpreter_is_refused(tmp_path: Path) -> None:
    table = _table(venv_spaces=1, base_spaces=1)
    assert _launcher_decision(LAUNCHER, table, tolerate=True, tmp_path=tmp_path) == [5100, 5101]
    assert _loop_motive(table, True, tmp_path) == "API_NON_CONFORME"


@WINDOWS
@pytest.mark.parametrize(("venv_spaces", "base_spaces"), [(1, 3), (2, 2)], ids=["base_trois", "venv_deux"])
def test_guard_any_other_width_is_refused(tmp_path: Path, venv_spaces: int, base_spaces: int) -> None:
    table = _table(venv_spaces, base_spaces)
    assert _launcher_decision(LAUNCHER, table, tolerate=True, tmp_path=tmp_path) == [5100, 5101]
    assert _loop_motive(table, True, tmp_path) == "API_NON_CONFORME"
