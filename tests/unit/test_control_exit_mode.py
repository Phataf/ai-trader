"""Alerte sur le mode du compte à l'émission d'une sortie (1.7.3, partie sorties, lot S3 ; option U).

Le suivi d'une sortie par ticket suppose la couverture (``RETAIL_HEDGING``), seul mode admis. Si le mode lu est autre,
ou s'il n'a pas pu être lu, la passerelle refuse la session entière : aucune sortie n'est émise par le système. Seul le
stop serveur limite alors la perte, sans la garantir ; le gardien n'est ni chargé ni qualifié : il ne protège rien. La
fonction rend l'alerte, sans rien changer à ce qui part.
Son appel, une fois par compte et par changement de mode, se branchera avec l'émission des sorties.
"""

from __future__ import annotations

import dataclasses
import inspect

import pytest

from traderia.control.exit_mode import ExitModeAlert, exit_mode_alert
from traderia.control.exits import next_step
from traderia.core.contracts.account import ALLOWED_MARGIN_MODES
from traderia.core.contracts.enums import MarginMode

pytestmark = pytest.mark.unit

A = "xm-demo-a"


def test_a_hedging_account_raises_no_alert() -> None:
    assert exit_mode_alert(A, MarginMode.RETAIL_HEDGING) is None


@pytest.mark.parametrize("mode", [MarginMode.RETAIL_NETTING, MarginMode.EXCHANGE, MarginMode.UNKNOWN])
def test_any_other_mode_raises_an_alert_naming_the_account_and_the_mode(mode: MarginMode) -> None:
    alert = exit_mode_alert(A, mode)
    assert alert == ExitModeAlert(account_ref=A, margin_mode=mode, why=alert.why if alert else "")
    assert alert is not None and mode.value in alert.why


def test_an_unread_mode_raises_an_alert_too() -> None:
    """Une valeur inconnue n'est jamais « couverture »."""
    alert = exit_mode_alert(A, None)
    assert alert is not None and alert.margin_mode is None and "illisible" in alert.why


def test_every_mode_is_answered_without_raising() -> None:
    answered = {mode: exit_mode_alert(A, mode) for mode in MarginMode}
    assert {mode for mode, alert in answered.items() if alert is None} == set(ALLOWED_MARGIN_MODES)


def test_the_exit_decision_does_not_depend_on_the_alert() -> None:
    """L'alerte ne porte rien qui puisse retenir une sortie, et l'avis de sortie ne lit pas le mode du compte."""
    assert {f.name for f in dataclasses.fields(ExitModeAlert)} == {"account_ref", "margin_mode", "why"}
    assert set(inspect.signature(next_step).parameters) == {"duty", "positions", "read", "now"}
