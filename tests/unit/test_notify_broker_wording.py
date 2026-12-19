"""Notifications du jalon 1.9 : un message ne présente jamais une pause locale ni un arrêt comme une fermeture
confirmée par le courtier (instruction du propriétaire « Mise en service, MVP 1 d'abord », point 3). Tests d'abord.

La pause n'agit que sur les nouvelles entrées : elle ne ferme rien. L'arrêt d'urgence demande la fermeture ; seule la
réconciliation avec le courtier la confirme, et ce message ne le fait pas.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from traderia.core.contracts.enums import KillSwitchOrigin
from traderia.notify.messages import entries_paused, render, trading_stopped

pytestmark = pytest.mark.unit

AT = datetime(2026, 12, 16, 16, 30, tzinfo=UTC)
# Formes qui affirmeraient une fermeture faite ou confirmée.
CLAIMS = ("positions fermées", "positions sont fermées", "fermeture confirmée", "fermeture effectuée", "fermées par le")


@pytest.mark.parametrize("origin", list(KillSwitchOrigin))
def test_pause_says_it_closes_nothing(origin: KillSwitchOrigin) -> None:
    text = render(entries_paused(origin, AT))
    assert "Aucune nouvelle position ne sera ouverte" in text
    assert "Les positions existantes ne sont pas fermées par cette pause" in text
    assert "courtier" not in text  # une pause locale ne parle pas au nom du courtier


@pytest.mark.parametrize("origin", list(KillSwitchOrigin))
def test_stop_asks_for_closure_without_claiming_it(origin: KillSwitchOrigin) -> None:
    text = render(trading_stopped(origin, AT))
    assert "fermeture des positions demandée" in text
    assert "non confirmée par ce message" in text
    assert "document signé" in text
    lowered = text.lower()
    assert not any(claim in lowered for claim in CLAIMS)


def test_no_message_claims_a_broker_confirmed_closure() -> None:
    for origin in KillSwitchOrigin:
        for text in (render(entries_paused(origin, AT)), render(trading_stopped(origin, AT))):
            assert "confirmée par le courtier" not in text
