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

from tests.factories import NOW, intent
from tests.pg_support import PgTestDatabase
from tests.unit.test_compliance_rules import risk
from tests.unit.test_control_commands import BINDING, RING, SETTINGS, compliance
from traderia.control.commands import CommandRefusedError
from traderia.control.issuance import CommandIssuer, CommandReplayError
from traderia.core.contracts import ComplianceDecision, OrderCommand, RiskDecision, TradeIntent
from traderia.storage.db.records import ContractStore

pytestmark = pytest.mark.integration

AT = NOW + timedelta(seconds=1)


def recorded_intent(pg_db: PgTestDatabase, **over: Any) -> TradeIntent:
    the_intent = intent(**over)
    ContractStore(pg_db.as_role("tia_strategy")).put(the_intent)  # l'auteur enregistre son intention
    return the_intent


def issuer(pg_db: PgTestDatabase) -> CommandIssuer:
    return CommandIssuer(pg_db.as_role("tia_control"), keyring=RING, binding=BINDING, settings=SETTINGS)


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
    r2, c2 = approvals(the_intent)
    with pytest.raises(CommandReplayError):
        issuer(pg_db).issue(intent=the_intent, risk=r2, compliance=c2, now=AT)
    control = ContractStore(pg_db.as_role("tia_control"))
    assert control.get(RiskDecision, decision_id=r2.decision_id) is None
    assert control.get(ComplianceDecision, decision_id=c2.decision_id) is None


def test_an_unrecorded_intent_is_refused(pg_db: PgTestDatabase) -> None:
    the_intent = intent()  # jamais enregistrée par une stratégie
    r, c = approvals(the_intent)
    with pytest.raises(CommandRefusedError, match="enregistrée"):
        issuer(pg_db).issue(intent=the_intent, risk=r, compliance=c, now=AT)
    assert ContractStore(pg_db.as_role("tia_control")).get(RiskDecision, decision_id=r.decision_id) is None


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
    with pytest.raises(CommandRefusedError):
        issuer(pg_db).issue(intent=the_intent, risk=forged, compliance=c, now=AT)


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

    threads = [threading.Thread(target=contender) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(outcomes) == ["issued", "replay", "replay", "replay"]
