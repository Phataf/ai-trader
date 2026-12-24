"""Cadence initiale de 30 minutes (corrections avant lancement, point g) : boucle et interface alignées.

Test rédigé par le chantier 4. La période par défaut de la boucle (``-PeriodeMinutes`` de
``ops/windows/observation-loop.ps1``) est égale à ``DEFAULT_PERIOD_MINUTES`` du lecteur de la série, et vaut 30.
Sinon, une boucle saine à 60 face à une interface à 30 atteint pile le seuil « en retard » (2 × 30 min + 240 s), et
l'écran l'affiche à tort.
"""

from __future__ import annotations

import re

import pytest

from tests.ops_loop_support import LOOP_SCRIPT
from traderia.api import observation_series

pytestmark = pytest.mark.unit


def _loop_default_period() -> int:
    text = LOOP_SCRIPT.read_text(encoding="utf-8-sig")
    pattern = re.compile(r"^\s*\[string\]\$PeriodeMinutes = '([0-9]+)'\s*$")
    values = [match.group(1) for line in text.splitlines() if (match := pattern.fullmatch(line))]
    assert len(values) == 1, f"PeriodeMinutes : {len(values)} valeur(s) par défaut dans le script de la boucle"
    return int(values[0])


def test_the_loop_default_period_is_the_reader_default_period() -> None:
    assert _loop_default_period() == observation_series.DEFAULT_PERIOD_MINUTES == 30
