"""Émission des commandes signées, partie hors base (jalon 1.6, incrément 3) : une commande que l'assemblage refuse
n'existe jamais, et ce refus tient même si la base échoue. L'enregistrement des décisions refusées est dans
``test_control_refused_decisions.py``, l'usage unique et l'anti-rejeu dans ``tests/integration/test_pg_issuance.py``."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any, NoReturn

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW, intent
from tests.unit.test_compliance_rules import risk
from tests.unit.test_control_commands import BINDING, RING, SETTINGS, _rejected_risk, compliance
from traderia.control.commands import CommandRefusedError
from traderia.control.issuance import CommandIssuer, CommandReplayError
from traderia.core.ports import FixedClock
from traderia.storage.audit import AuditLog, verify_audit


class UntouchableEngine:
    """Moteur de base qui échoue au moindre usage : prouve qu'un refus d'assemblage ne dépend pas de la base."""

    def __getattr__(self, name: str) -> NoReturn:
        raise AssertionError(f"base en échec ({name})")


def issuer(audit: AuditLog) -> CommandIssuer:
    return CommandIssuer(
        UntouchableEngine(),  # type: ignore[arg-type]
        audit=audit,
        keyring=RING,
        binding=BINDING,
        settings=SETTINGS,
    )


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
def test_an_assembly_refusal_stands_and_is_audited_with_a_broken_base(over: dict[str, Any], tmp_path: Path) -> None:
    audit = AuditLog(tmp_path / "audit.jsonl", FixedClock(NOW), actor="control")
    the_intent = intent(account_ref=over.get("intent_account", "xm-demo-a"))
    decision = risk(the_intent.intent_id)
    if over.get("risk") == "rejected":
        decision = _rejected_risk(the_intent.intent_id)
    now = NOW + (timedelta(minutes=10) if over.get("late") else timedelta(seconds=1))
    with pytest.raises(CommandRefusedError) as refused:
        issuer(audit).issue(intent=the_intent, risk=decision, compliance=compliance(the_intent.intent_id), now=now)
    [event] = audit.events()
    assert (event.category, event.action, event.subject_id) == (
        "ORDER",
        "order_command.refused",
        str(the_intent.intent_id),
    )
    assert event.payload["reason"] == "assembly"
    assert event.payload["detail"] == str(refused.value)
    assert event.payload["account_ref"] == the_intent.account_ref
    assert event.payload["risk_decision_id"] == str(decision.decision_id)
    assert "command_id" not in event.payload  # aucune commande n'a existé
    assert verify_audit(tmp_path / "audit.jsonl").events == 1


class BrokenAudit:
    def record(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise OSError("journal d'audit indisponible")


def test_an_audit_failure_is_reported_and_the_refusal_stands() -> None:
    the_intent = intent()
    refusing = CommandIssuer(
        UntouchableEngine(),  # type: ignore[arg-type]
        audit=BrokenAudit(),  # type: ignore[arg-type]
        keyring=RING,
        binding=BINDING,
        settings=SETTINGS,
    )
    with capture_logs() as logs, pytest.raises(CommandRefusedError):
        refusing.issue(
            intent=the_intent,
            risk=_rejected_risk(the_intent.intent_id),
            compliance=compliance(the_intent.intent_id),
            now=NOW + timedelta(seconds=1),
        )
    assert [log["event"] for log in logs] == [
        "order_command_refused",
        "order_command_refusal_audit_failed",
        "order_command_refused_decisions_not_stored",  # la base de cet essai échoue aussi
    ]
    assert logs[1]["log_level"] == "error"
