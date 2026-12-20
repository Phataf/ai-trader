"""Notes fixes du rapport D12 (relecture du code par le chantier 6, R2, R4 et R6 ; arbitrage de Principal du
2026-12-20, voie i) : trois phrases constantes, de même nature que ``scope``, identiques dans tout rapport, lu ou
refusé.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.unit.test_mt5_d12_launch import LOOP, Launch
from traderia.mt5 import d12_launch as d12

pytestmark = pytest.mark.unit

EXPECTED = (
    "état du terminal et du compte vérifié à l'ouverture seulement : ils ne sont pas relus pendant les lectures de "
    "marché",
    "lire result avant data_origin : un refus survenu après le chargement du paquet porte une provenance sans "
    "aucune donnée lue",
    "écart d'horloge toujours présenté avec sa fenêtre (window_ms) : l'heure UTC retenue est celle d'après l'appel",
)


def test_the_notes_are_the_three_fixed_sentences() -> None:
    assert d12.NOTES == EXPECTED


def test_a_reading_carries_the_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    code, report, _ = Launch(tmp_path, monkeypatch, capsys).run()
    assert code == 0 and report["result"] == "lu"
    assert report["notes"] == list(EXPECTED)


def test_a_refusal_carries_the_same_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    launch = Launch(tmp_path, monkeypatch, capsys)
    launch.processes = [LOOP]
    code, report, _ = launch.run()
    assert code == 1 and report["result"] == "refus"
    assert report["notes"] == list(EXPECTED)


def test_a_refusal_before_the_package_carries_the_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    launch = Launch(tmp_path, monkeypatch, capsys)
    launch.accounts.write_text("accounts: []\n", encoding="utf-8")
    code, report, _ = launch.run()
    assert code == 1 and report["data_origin"] is None
    assert report["notes"] == list(EXPECTED)
