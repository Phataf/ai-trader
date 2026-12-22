"""Émission des commandes signées sur PostgreSQL (jalon 1.6, incrément 3) : usage unique et anti-rejeu par le magasin
des contrats (``storage/db/records.py``) et les tables en ajout seul de la migration 0001, sans registre concurrent.

- Une intention, une décision de risque et une décision de conformité ne servent qu'à une seule commande.
- La commande ne porte que sur une intention enregistrée par son auteur, à l'identique.
- Décisions et commande s'écrivent ensemble, ou rien.
"""

from __future__ import annotations

import threading
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import text

from tests.factories import NOW, intent
from tests.pg_support import PgTestDatabase
from tests.unit.test_compliance_rules import risk
from tests.unit.test_control_commands import BINDING, RING, SETTINGS, compliance
from traderia.control.commands import CommandRefusedError
from traderia.control.issuance import CommandIssuer, CommandReplayError
from traderia.core.contracts import ComplianceDecision, OrderCommand, RiskDecision, TradeIntent
from traderia.core.ports import FixedClock
from traderia.storage.audit import AuditLog
from traderia.storage.db.records import ContractStore
from traderia.storage.db.streams import PgChainedStream

pytestmark = pytest.mark.integration

AT = NOW + timedelta(seconds=1)
AUDIT_STREAM = "services.audit"


def recorded_intent(pg_db: PgTestDatabase, **over: Any) -> TradeIntent:
    the_intent = intent(**over)
    ContractStore(pg_db.as_role("tia_strategy")).put(the_intent)  # l'auteur enregistre son intention
    return the_intent


def audit_log(pg_db: PgTestDatabase) -> AuditLog:
    stream = PgChainedStream(pg_db.as_role("tia_control"), "audit_events", AUDIT_STREAM)
    return AuditLog(stream, FixedClock(NOW), actor="control")


def issuer(pg_db: PgTestDatabase) -> CommandIssuer:
    control = pg_db.as_role("tia_control")
    return CommandIssuer(control, audit=audit_log(pg_db), keyring=RING, binding=BINDING, settings=SETTINGS)


def refusals(pg_db: PgTestDatabase, the_intent: TradeIntent) -> list[tuple[str, Any]]:
    """Événements d'audit de cette intention seulement : la base et le flux d'audit sont partagés par le module. Seule
    l'émission réussie (``order_command.issued``) est écartée : elle est vérifiée dans
    ``tests/integration/test_pg_issuance_audit.py``. Tout autre événement reste visible ici."""
    subject = str(the_intent.intent_id)
    return [
        (e.action, e.payload.get("reason"))
        for e in audit_log(pg_db).events()
        if e.subject_id == subject and e.action != "order_command.issued"
    ]


def issuance_rows(pg_db: PgTestDatabase) -> tuple[int, ...]:
    """Lignes des registres d'émission ; la base étant partagée, les tests comparent un avant et un après."""
    with pg_db.engine.connect() as connection:
        return tuple(
            connection.execute(text(f"SELECT count(*) FROM tia.{table}")).scalar_one()  # noqa: S608 - noms fixes
            for table in ("commands", "order_commands", "risk_decisions", "compliance_decisions")
        )


def approvals(the_intent: TradeIntent) -> tuple[RiskDecision, ComplianceDecision]:
    return risk(the_intent.intent_id), compliance(the_intent.intent_id)


def test_an_issued_command_is_stored_with_its_decisions_and_verifies(pg_db: PgTestDatabase) -> None:
    the_intent = recorded_intent(pg_db)
    r, c = approvals(the_intent)
    command = issuer(pg_db).issue(intent=the_intent, risk=r, compliance=c, now=AT)
    store = ContractStore(pg_db.as_role("tia_control"))
    assert store.get(OrderCommand, command_id=command.command_id) == command
    assert store.get(RiskDecision, decision_id=r.decision_id) == r
    assert store.get(ComplianceDecision, decision_id=c.decision_id) == c
    RING.verify(command)


def test_decisions_already_recorded_by_the_engines_are_accepted_once(pg_db: PgTestDatabase) -> None:
    the_intent = recorded_intent(pg_db)
    r, c = approvals(the_intent)
    control = ContractStore(pg_db.as_role("tia_control"))
    control.put(r)
    control.put(c)
    issuer(pg_db).issue(intent=the_intent, risk=r, compliance=c, now=AT)


def test_an_intent_is_commanded_only_once(pg_db: PgTestDatabase) -> None:
    the_intent = recorded_intent(pg_db)
    r, c = approvals(the_intent)
    issuer(pg_db).issue(intent=the_intent, risk=r, compliance=c, now=AT)
    with pytest.raises(CommandReplayError):
        issuer(pg_db).issue(intent=the_intent, risk=r, compliance=c, now=AT)  # rejeu à l'identique
    r2, c2 = approvals(the_intent)
    with pytest.raises(CommandReplayError):
        issuer(pg_db).issue(intent=the_intent, risk=r2, compliance=c2, now=AT)  # nouvelles décisions, même intention


def test_a_replay_leaves_no_trace(pg_db: PgTestDatabase) -> None:
    the_intent = recorded_intent(pg_db)
    r, c = approvals(the_intent)
    issuer(pg_db).issue(intent=the_intent, risk=r, compliance=c, now=AT)
    before = issuance_rows(pg_db)
    r2, c2 = approvals(the_intent)
    with pytest.raises(CommandReplayError):
        issuer(pg_db).issue(intent=the_intent, risk=r2, compliance=c2, now=AT)
    control = ContractStore(pg_db.as_role("tia_control"))
    assert control.get(RiskDecision, decision_id=r2.decision_id) is None
    assert control.get(ComplianceDecision, decision_id=c2.decision_id) is None
    assert issuance_rows(pg_db) == before  # ni commande ni décision : les registres d'émission sont intacts
    assert refusals(pg_db, the_intent) == [("order_command.refused", "replay")]


def test_an_unrecorded_intent_is_refused(pg_db: PgTestDatabase) -> None:
    the_intent = intent()  # jamais enregistrée par une stratégie
    r, c = approvals(the_intent)
    before = issuance_rows(pg_db)
    with pytest.raises(CommandRefusedError, match="enregistrée"):
        issuer(pg_db).issue(intent=the_intent, risk=r, compliance=c, now=AT)
    assert ContractStore(pg_db.as_role("tia_control")).get(RiskDecision, decision_id=r.decision_id) is None
    assert issuance_rows(pg_db) == before
    assert refusals(pg_db, the_intent) == [("order_command.refused", "intent_not_recorded")]


def test_an_intent_differing_from_its_record_is_refused(pg_db: PgTestDatabase) -> None:
    the_intent = recorded_intent(pg_db)
    altered = the_intent.model_copy(update={"rationale": "justification réécrite après coup"})
    r, c = approvals(the_intent)
    with pytest.raises(CommandRefusedError, match="enregistrée"):
        issuer(pg_db).issue(intent=altered, risk=r, compliance=c, now=AT)


def test_a_decision_id_reused_with_another_content_is_refused(pg_db: PgTestDatabase) -> None:
    the_intent = recorded_intent(pg_db)
    r, c = approvals(the_intent)
    ContractStore(pg_db.as_role("tia_control")).put(r)
    forged = r.model_copy(update={"mandate_version": 2})
    before = issuance_rows(pg_db)  # la décision enregistrée avant reste, rien ne s'y ajoute
    with pytest.raises(CommandRefusedError):
        issuer(pg_db).issue(intent=the_intent, risk=forged, compliance=c, now=AT)
    assert issuance_rows(pg_db) == before
    assert refusals(pg_db, the_intent) == [("order_command.refused", "decision_conflict")]


def test_concurrent_issuers_produce_a_single_command(pg_db: PgTestDatabase) -> None:
    the_intent = recorded_intent(pg_db)
    outcomes: list[str] = []
    barrier = threading.Barrier(4)

    def contender() -> None:
        r, c = approvals(the_intent)
        barrier.wait(timeout=10)
        try:
            issuer(pg_db).issue(intent=the_intent, risk=r, compliance=c, now=AT)
            outcomes.append("issued")
        except CommandReplayError:
            outcomes.append("replay")

    before = issuance_rows(pg_db)
    threads = [threading.Thread(target=contender) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(outcomes) == ["issued", "replay", "replay", "replay"]
    assert issuance_rows(pg_db) == tuple(count + 1 for count in before)  # une commande, une paire de décisions
    assert refusals(pg_db, the_intent) == [("order_command.refused", "replay")] * 3


def test_a_refusal_is_audited_under_its_own_intent_only(pg_db: PgTestDatabase) -> None:
    issued = recorded_intent(pg_db)
    issuer(pg_db).issue(intent=issued, risk=risk(issued.intent_id), compliance=compliance(issued.intent_id), now=AT)
    refused = intent()  # jamais enregistrée
    with pytest.raises(CommandRefusedError):
        issuer(pg_db).issue(
            intent=refused, risk=risk(refused.intent_id), compliance=compliance(refused.intent_id), now=AT
        )
    assert refusals(pg_db, refused) == [("order_command.refused", "intent_not_recorded")]
    assert refusals(pg_db, issued) == []  # le refus d'une intention n'apparaît jamais sous une autre
