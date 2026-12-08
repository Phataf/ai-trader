"""Émission des commandes signées, partie hors base (jalon 1.6, incrément 3) : une commande que l'assemblage refuse
n'atteint jamais la base. Les cas d'usage unique et d'anti-rejeu sont dans ``tests/integration/test_pg_issuance.py``."""

from __future__ import annotations

from datetime import timedelta
from typing import Any, NoReturn

import pytest

from tests.factories import NOW, intent
from tests.unit.test_compliance_rules import risk
from tests.unit.test_control_commands import BINDING, RING, SETTINGS, _rejected_risk, compliance
from traderia.control.commands import CommandRefusedError
from traderia.control.issuance import CommandIssuer, CommandReplayError


class UntouchableEngine:
    """Moteur de base qui échoue au moindre usage : prouve qu'un refus d'assemblage ne lit ni n'écrit rien."""

    def __getattr__(self, name: str) -> NoReturn:
        raise AssertionError(f"la base ne doit pas être touchée ({name})")


def issuer() -> CommandIssuer:
    return CommandIssuer(UntouchableEngine(), keyring=RING, binding=BINDING, settings=SETTINGS)  # type: ignore[arg-type]


def test_a_replay_is_a_command_refusal() -> None:
    assert issubclass(CommandReplayError, CommandRefusedError)


@pytest.mark.parametrize(
    "over",
    [
        {"risk": "rejected"},
        {"intent_account": "xm-demo-b"},
        {"late": True},
    ],
    ids=["risk-rejected", "account-not-bound", "intent-expired"],
)
def test_an_assembly_refusal_never_reaches_the_database(over: dict[str, Any]) -> None:
    the_intent = intent(account_ref=over.get("intent_account", "xm-demo-a"))
    decision = risk(the_intent.intent_id)
    if over.get("risk") == "rejected":
        decision = _rejected_risk(the_intent.intent_id)
    now = NOW + (timedelta(minutes=10) if over.get("late") else timedelta(seconds=1))
    with pytest.raises(CommandRefusedError):
        issuer().issue(intent=the_intent, risk=decision, compliance=compliance(the_intent.intent_id), now=now)
