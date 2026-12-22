"""Audit d'une émission réussie sur PostgreSQL. L'événement ``order_command.issued`` s'écrit dans le flux d'audit
chaîné partagé (``audit_events``) tel que le schéma est aujourd'hui : aucune migration. Il suit l'émission, et un rejeu
ne l'écrit jamais une seconde fois.

Les assistants viennent de ``tests/integration/test_pg_issuance.py``, dont le flux et les rôles sont ceux-ci."""

from __future__ import annotations

import contextlib
import threading
from datetime import timedelta
from typing import Any

import pytest

from tests.factories import NOW
from tests.integration.test_pg_issuance import AUDIT_STREAM, approvals, audit_log, issuer, recorded_intent
from tests.pg_support import PgTestDatabase
from traderia.control.issuance import CommandReplayError
from traderia.core.contracts import TradeIntent
from traderia.storage.audit import verify_audit
from traderia.storage.db.streams import PgChainedStream

pytestmark = pytest.mark.integration

AT = NOW + timedelta(seconds=1)


def events(pg_db: PgTestDatabase, the_intent: TradeIntent) -> list[tuple[str, Any]]:
    """Tous les événements d'audit de cette intention, dans l'ordre du flux."""
    subject = str(the_intent.intent_id)
    return [(e.action, e.payload.get("reason")) for e in audit_log(pg_db).events() if e.subject_id == subject]


def test_an_issued_command_is_audited_on_the_current_schema(pg_db: PgTestDatabase) -> None:
    the_intent = recorded_intent(pg_db)
    r, c = approvals(the_intent)
    command = issuer(pg_db).issue(intent=the_intent, risk=r, compliance=c, now=AT)
    [event] = [e for e in audit_log(pg_db).events() if e.subject_id == str(the_intent.intent_id)]
    assert (event.category, event.action) == ("ORDER", "order_command.issued")
    assert event.payload["command_id"] == str(command.command_id)
    assert event.payload["risk_decision_id"] == str(r.decision_id)
    assert event.payload["compliance_decision_id"] == str(c.decision_id)
    assert "signature" not in event.payload
    shared = PgChainedStream(pg_db.as_role("tia_control"), "audit_events", AUDIT_STREAM)
    assert verify_audit(shared).events >= 1  # la chaîne partagée reste entière


def test_a_replay_after_an_issue_is_audited_after_it(pg_db: PgTestDatabase) -> None:
    the_intent = recorded_intent(pg_db)
    r, c = approvals(the_intent)
    issuer(pg_db).issue(intent=the_intent, risk=r, compliance=c, now=AT)
    r2, c2 = approvals(the_intent)
    with pytest.raises(CommandReplayError):
        issuer(pg_db).issue(intent=the_intent, risk=r2, compliance=c2, now=AT)
    assert events(pg_db, the_intent) == [("order_command.issued", None), ("order_command.refused", "replay")]


def test_concurrent_issuers_audit_a_single_issue(pg_db: PgTestDatabase) -> None:
    the_intent = recorded_intent(pg_db)
    barrier = threading.Barrier(4)

    def contender() -> None:
        r, c = approvals(the_intent)
        barrier.wait(timeout=10)
        with contextlib.suppress(CommandReplayError):  # trois des quatre perdent ; seul l'audit est compté ici
            issuer(pg_db).issue(intent=the_intent, risk=r, compliance=c, now=AT)

    threads = [threading.Thread(target=contender, daemon=True) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not any(thread.is_alive() for thread in threads), "un émetteur attend encore"
    seen = events(pg_db, the_intent)
    assert seen.count(("order_command.issued", None)) == 1
    assert seen.count(("order_command.refused", "replay")) == 3
    assert len(seen) == 4
