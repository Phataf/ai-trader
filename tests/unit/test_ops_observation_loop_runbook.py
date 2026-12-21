"""Runbook et en-tête de la boucle après les corrections avant lancement (points a, b, c, d, g et CR-3).

Le runbook dit ce que le code fait désormais : console ordinaire non élevée, période de 30 minutes par défaut, borne
de 480 minutes, arrêt du lanceur expiré sans jamais arrêter uv, refus des autres lectures. Les phrases épinglées
ici sont celles que la demande de lancement reprendra mot pour mot.
"""

from __future__ import annotations

import pytest

from tests.ops_loop_support import LOOP_SCRIPT, ROOT

pytestmark = pytest.mark.unit

RUNBOOK = ROOT / "docs" / "runbook" / "observation-periodique.md"
CONSOLE = "console Windows PowerShell 5.1 ordinaire, non élevée"
UV_RULE = (
    "La boucle n'arrête jamais uv lui-même, comme le lanceur.",
    "uv sort de lui-même quand son enfant Python est arrêté ; l'arrêter laisserait cet enfant orphelin.",
    "Les descendants de uv nés après le départ sont arrêtés, puis le lanceur.",
    "Si uv est encore présent à la relecture, la boucle sort en `LANCEUR_NON_ARRETE` ; elle ne le tue pas.",
)
AVAILABILITY = (
    "tout PowerShell élevé ou d'un autre utilisateur ouvert sur le poste",
    "C'est une question de disponibilité, pas de sécurité",
)


def _runbook() -> str:
    # une phrase peut être coupée en fin de ligne : les sauts de ligne comptent comme des espaces
    return " ".join(RUNBOOK.read_text(encoding="utf-8").split())


def test_the_runbook_asks_for_an_ordinary_unelevated_console() -> None:
    text = _runbook()
    assert CONSOLE in text
    assert "console PowerShell élevée" not in text
    assert "console élevée permet" not in text
    for phrase in AVAILABILITY:
        assert phrase in text, phrase


def test_the_loop_header_asks_for_the_same_console() -> None:
    header = LOOP_SCRIPT.read_text(encoding="utf-8-sig")
    assert CONSOLE in header
    assert "console PowerShell élevée" not in header


def test_the_runbook_gives_the_30_minute_default_and_the_480_minute_bound() -> None:
    text = _runbook()
    assert "-PeriodeMinutes 60" not in text and "(60 par défaut)" not in text
    assert "30 par défaut" in text and "period_minutes" in text
    assert "480 minutes" in text and "`BORNE_DE_DUREE`" in text


def test_the_runbook_states_the_uv_rule_word_for_word() -> None:
    text = _runbook()
    for sentence in UV_RULE:
        assert sentence in text, sentence


@pytest.mark.parametrize(
    "motive",
    ["HISTO_EN_COURS", "OBSERVATION_EN_COURS", "LANCEUR_NON_ARRETE", "LANCEUR_VIVANT", "LECTURE_EN_COURS"],
)
def test_the_runbook_names_each_new_motive(motive: str) -> None:
    assert f"`{motive}`" in _runbook()
