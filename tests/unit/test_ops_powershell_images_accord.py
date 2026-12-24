"""Une seule liste de vérité des images PowerShell, tenue d'accord partout où une lecture reconnaît une autre lecture
(corrections avant lancement, point b) : la boucle d'observation, le lanceur d'observation, les modules de D12 et de
HISTO-XM et leurs enveloppes. Une image ajoutée d'un seul côté laisserait une console invisible de l'autre.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from traderia.mt5 import d12_launch as d12
from traderia.mt5 import histo_launch as histo

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
WINDOWS_OPS = ROOT / "ops" / "windows"
IMAGES = frozenset({"powershell.exe", "pwsh.exe", "powershell_ise.exe"})


def _read(name: str) -> str:
    return (WINDOWS_OPS / name).read_text("utf-8-sig")


def _items(listing: str) -> list[str]:
    return re.findall(r"'([^']*)'", listing)


def _single(pattern: str, text: str) -> list[str]:
    found: list[str] = re.findall(pattern, text, re.MULTILINE)
    assert len(found) == 1, pattern
    return _items(found[0])


def test_the_loop_lists_the_three_images() -> None:
    images = _single(
        r"^Set-Variable -Name SHELL_IMAGES -Value @\(([^)]*)\) -Option Constant\r?$", _read("observation-loop.psm1")
    )
    assert len(images) == len(IMAGES) and frozenset(images) == IMAGES


def test_the_launcher_lists_the_three_images() -> None:
    images = _single(r"^\s*\$coquilles = @\(([^)]*)\)\r?$", _read("observation-launch.ps1"))
    assert len(images) == len(IMAGES) and frozenset(images) == IMAGES


def test_the_d12_module_lists_the_three_images() -> None:
    assert frozenset(d12.POWERSHELL_IMAGES) == IMAGES


def test_every_d12_wrapper_list_is_the_same_and_no_image_is_named_elsewhere() -> None:
    text = _read("d12-launch.ps1")
    lists: list[str] = re.findall(r"^\s*\$images = @\(([^)]*)\)\r?$", text, re.MULTILINE)
    assert len(lists) == 2  # Get-ObservationConflicts et Get-HistoConflicts
    for listing in lists:
        images = _items(listing)
        assert len(images) == len(IMAGES) and frozenset(images) == IMAGES
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    for image in IMAGES:
        assert code.count(f"'{image}'") == len(lists), image


def test_the_histo_module_lists_the_three_images() -> None:
    assert frozenset(histo.POWERSHELL_IMAGES) == IMAGES


def test_every_histo_wrapper_list_is_the_same_and_no_image_is_named_elsewhere() -> None:
    text = _read("histo-launch.ps1")
    lists: list[str] = re.findall(r"^\s*\$images = @\(([^)]*)\)\r?$", text, re.MULTILINE)
    assert len(lists) == 2  # Get-ObservationConflicts et Get-D12Conflicts
    for listing in lists:
        images = _items(listing)
        assert len(images) == len(IMAGES) and frozenset(images) == IMAGES
    code = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    for image in IMAGES:
        assert code.count(f"'{image}'") == len(lists), image


def test_the_launcher_knows_the_d12_and_histo_wrappers() -> None:
    readings = _single(r"^\s*\$lectures = @\(([^)]*)\)\r?$", _read("observation-launch.ps1"))
    assert d12.D12_WRAPPER_SCRIPT in readings
    assert d12.HISTO_WRAPPER_SCRIPT in readings
