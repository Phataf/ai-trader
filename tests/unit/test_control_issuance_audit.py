"""Audit d'une émission réussie (service de contrôle). Un événement ``ORDER`` / ``order_command.issued`` suit la
transaction d'émission, sans contenu signé ni texte libre. Son échec est signalé, et la commande n'est jamais rendue à
l'appelant : une ouverture non auditée ne part pas.

La base est remplacée par un magasin en mémoire ; la partie PostgreSQL est dans
``tests/integration/test_pg_issuance_audit.py``."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any, NoReturn, cast
from uuid import UUID

import pytest
from sqlalchemy import Engine
from structlog.testing import capture_logs

from tests.factories import NOW, intent
from tests.unit.test_compliance_rules import risk
from tests.unit.test_control_commands import BINDING, RING, SETTINGS, compliance
from traderia.control import issuance
from traderia.control.issuance import CommandIssuer, CommandReplayError, OpeningNotAuditedError
from traderia.core.contracts import TradeIntent
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.storage.audit import AuditLog, verify_audit

AT = NOW + timedelta(seconds=1)
ISSUED_FIELDS = {"command_id", "account_ref", "mode", "risk_decision_id", "compliance_decision_id", "key_id"}


class MemoryStore:
    """Magasin des contrats en mémoire : l'intention est enregistrée ; ``used_by`` simule une intention déjà servie."""

    def __init__(self, steps: list[str], recorded: TradeIntent, used_by: UUID | None) -> None:
        self._steps = steps
        self._recorded = recorded
        self._used_by = used_by

    def get(self, kind: type[Any], **_: Any) -> Any:
        return self._recorded if kind is TradeIntent else None

    def command_using(self, **_: Any) -> UUID | None:
        return self._used_by

    def put(self, item: Any, *, connection: Any) -> None:
        self._steps.append(f"put:{type(item).__name__}")


class MemoryEngine:
    """La transaction note sa validation, qui n'a lieu que si rien n'a levé dans le bloc."""

    def __init__(self, steps: list[str]) -> None:
        self._steps = steps

    @contextmanager
    def begin(self) -> Iterator[object]:
        yield object()
        self._steps.append("commit")


class NotedAudit:
    """Journal d'audit réel, qui note aussi son passage dans la suite des étapes."""

    def __init__(self, steps: list[str], log: AuditLog) -> None:
        self._steps = steps
        self._log = log

    def record(self, category: Any, action: str, **kwargs: Any) -> Any:
        self._steps.append(f"audit:{action}")
        return self._log.record(category, action, **kwargs)


class BrokenAudit:
    def record(self, *args: Any, **kwargs: Any) -> NoReturn:
        raise OSError("journal d'audit indisponible")


def issuer(
    monkeypatch: pytest.MonkeyPatch, steps: list[str], the_intent: TradeIntent, audit: Any, used_by: UUID | None = None
) -> CommandIssuer:
    store = MemoryStore(steps, the_intent, used_by)
    monkeypatch.setattr(issuance, "ContractStore", lambda engine: store)
    return CommandIssuer(
        cast(Engine, MemoryEngine(steps)),
        audit=audit,
        keyring=RING,
        binding=BINDING,
        settings=SETTINGS,
    )


def test_an_issued_command_is_audited_after_its_transaction(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    steps: list[str] = []
    log = AuditLog(tmp_path / "audit.jsonl", FixedClock(NOW), actor="control")
    the_intent = intent()
    r, c = risk(the_intent.intent_id), compliance(the_intent.intent_id)
    command = issuer(monkeypatch, steps, the_intent, NotedAudit(steps, log)).issue(
        intent=the_intent, risk=r, compliance=c, now=AT
    )
    assert steps == [
        "put:RiskDecision",
        "put:ComplianceDecision",
        "put:OrderCommand",
        "commit",
        "audit:order_command.issued",
    ]
    [event] = log.events()
    assert (event.category, event.action, event.subject_id) == (
        "ORDER",
        "order_command.issued",
        str(the_intent.intent_id),
    )
    assert event.payload == {
        "command_id": str(command.command_id),
        "account_ref": command.account_ref,
        "mode": command.mode.value,
        "risk_decision_id": str(r.decision_id),
        "compliance_decision_id": str(c.decision_id),
        "key_id": command.key_id,
    }
    assert set(event.payload) == ISSUED_FIELDS  # ni signature, ni contenu signé, ni texte libre
    assert command.signature is not None
    assert command.signature not in event.payload.values()
    assert verify_audit(tmp_path / "audit.jsonl").events == 1


def test_a_replay_is_never_audited_as_issued(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    steps: list[str] = []
    log = AuditLog(tmp_path / "audit.jsonl", FixedClock(NOW), actor="control")
    the_intent = intent()
    replaying = issuer(monkeypatch, steps, the_intent, NotedAudit(steps, log), used_by=uuid7())
    with pytest.raises(CommandReplayError):
        replaying.issue(
            intent=the_intent, risk=risk(the_intent.intent_id), compliance=compliance(the_intent.intent_id), now=AT
        )
    assert "commit" not in steps
    assert [e.action for e in log.events()] == ["order_command.refused"]


def test_an_issue_audit_failure_is_reported_and_the_command_is_kept_back(monkeypatch: pytest.MonkeyPatch) -> None:
    steps: list[str] = []
    the_intent = intent()
    with capture_logs() as logs, pytest.raises(OpeningNotAuditedError) as caught:
        issuer(monkeypatch, steps, the_intent, BrokenAudit()).issue(
            intent=the_intent, risk=risk(the_intent.intent_id), compliance=compliance(the_intent.intent_id), now=AT
        )
    assert "commit" in steps  # la commande est écrite : son intention ne servira jamais deux fois
    assert caught.value.__cause__ is None
    assert caught.value.__context__ is None
    assert [log["event"] for log in logs] == ["order_command_issued", "order_command_issue_audit_failed"]
    failed = logs[1]
    assert failed["log_level"] == "critical"
    assert set(failed) == {"event", "log_level", "command_id", "intent_id", "account_ref", "error_type"}
    assert failed["error_type"] == "OSError"
    assert all("indisponible" not in str(value) for value in failed.values())  # jamais le texte de l'erreur
