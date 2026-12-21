"""Test croisé entre le lecteur de la série (API) et le module de la boucle d'observation.

Le lecteur et la boucle partagent des constantes du contrat d'écriture v1.3 : la borne d'un passage, le dossier
d'archives, le dossier en cours et la limite d'entrées du dossier final. Chaque test lit les deux fichiers et échoue
si les valeurs divergent. Rien n'est lancé : seul le texte du module est lu.
"""

from __future__ import annotations

import re

import pytest

from tests.ops_loop_support import LOOP_MODULE
from traderia.api import observation_series

pytestmark = pytest.mark.unit


def _loop_constant(name: str) -> str:
    text = LOOP_MODULE.read_text(encoding="utf-8-sig")
    pattern = re.compile(rf"^Set-Variable -Name {name} -Value (.+) -Option Constant$")
    values = [match.group(1) for line in text.splitlines() if (match := pattern.fullmatch(line))]
    assert len(values) == 1, f"{name} : {len(values)} définition(s) dans le module de la boucle"
    return values[0]


def _loop_int(name: str) -> int:
    raw = _loop_constant(name)
    assert re.fullmatch(r"[0-9]+", raw), f"{name} : {raw!r} n'est pas un entier"
    return int(raw)


def _loop_text(name: str) -> str:
    raw = _loop_constant(name)
    match = re.fullmatch(r"'([^']*)'", raw)
    assert match is not None, f"{name} : {raw!r} n'est pas une chaîne entre apostrophes"
    return match.group(1)


def test_the_pass_bound_is_the_same_in_the_reader_and_the_loop() -> None:
    assert _loop_int("OBSERVATION_PASS_BOUND_SECONDS") == observation_series.OBSERVATION_PASS_BOUND_SECONDS == 240


def test_the_publication_grace_is_the_loop_pass_bound() -> None:
    assert _loop_int("OBSERVATION_PASS_BOUND_SECONDS") == observation_series.PUBLICATION_GRACE_SECONDS


def test_the_archive_folder_has_the_same_name_in_the_reader_and_the_loop() -> None:
    assert _loop_text("OBSERVATION_ARCHIVE_DIR") == observation_series.OBSERVATION_ARCHIVE_DIR == "archives"


def test_the_in_progress_folder_has_the_same_name_in_the_reader_and_the_loop() -> None:
    assert _loop_text("OBSERVATION_IN_PROGRESS_DIR") == observation_series.IN_PROGRESS_DIR == "en-cours"


def test_the_final_folder_entry_limit_is_the_same_in_the_reader_and_the_loop() -> None:
    assert _loop_int("OBSERVATION_DIR_MAX_ENTRIES") == 5000
    assert _loop_int("OBSERVATION_DIR_MAX_ENTRIES") == observation_series.MAX_DIR_ENTRIES
