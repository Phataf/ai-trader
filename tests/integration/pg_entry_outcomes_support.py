"""Préparations des essais PostgreSQL de la preuve d'audit : une intention, son événement d'audit, son issue.

Rien n'est écrit par l'administrateur : chaque rôle écrit ce qu'il a le droit d'écrire. Données fictives, bases
jetables."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from tests.entry_proof_support import ACTIONS
from tests.factories import command, intent
from tests.integration.test_pg_issuance import audit_log
from tests.integration.test_pg_records import decisions
from tests.pg_support import PgTestDatabase
from traderia.core.contracts import AuditEvent, OrderCommand, TradeIntent
from traderia.core.ids import order_comment, uuid7
from traderia.storage.db.entry_outcomes import EntryOutcome, OutcomeRefusal, OutcomeRefusedError, PgEntryOutcomes
from traderia.storage.db.records import ContractStore


def wanted_by(db: PgTestDatabase, account: str, **over: Any) -> TradeIntent:
    """Intention enregistrée par son auteur, sans commande ni issue."""
    the_intent = intent(account_ref=account, **over)
    ContractStore(db.as_role("tia_strategy")).put(the_intent)
    return the_intent


def opening(
    db: PgTestDatabase, account: str, *, the_intent: TradeIntent | None = None, write: bool = True, **over: Any
) -> OrderCommand:
    """Ouverture signée, avec ses décisions, **sans** audit ni issue. ``write=False`` : la commande reste à écrire."""
    wanted = the_intent or wanted_by(db, account)
    risk, compliance = decisions(wanted.intent_id)
    command_id = uuid7()
    base: dict[str, Any] = {
        "command_id": command_id,
        "comment": order_comment(command_id),
        "account_ref": account,
        "intent_id": wanted.intent_id,
        "risk_decision_id": risk.decision_id,
        "compliance_decision_id": compliance.decision_id,
    }
    order = command(**{**base, **over})
    control = ContractStore(db.as_role("tia_control"))
    for item in (risk, compliance, *((order,) if write else ())):
        control.put(item)
    return order


def proven_opening(db: PgTestDatabase, account: str, **over: Any) -> OrderCommand:
    order = opening(db, account, **over)
    proven(db, order)
    return order


def outcomes(db: PgTestDatabase) -> PgEntryOutcomes:
    return PgEntryOutcomes(db.as_role("tia_control"))


def event_of(db: PgTestDatabase, outcome: EntryOutcome, intent_id: UUID, account: str, **over: Any) -> AuditEvent:
    """L'événement d'audit qu'exige cette issue. ``over`` change ou ajoute des champs de sa charge."""
    payload: dict[str, Any] = {"account_ref": account, "reason": "essai", **over}
    return audit_log(db).record("ORDER", ACTIONS[outcome], subject_id=str(intent_id), payload=payload)


def settle(db: PgTestDatabase, the_intent: TradeIntent, outcome: EntryOutcome) -> AuditEvent:
    event = event_of(db, outcome, the_intent.intent_id, the_intent.account_ref)
    outcomes(db).record(the_intent.intent_id, outcome, event)
    return event


def proven(db: PgTestDatabase, order: OrderCommand) -> AuditEvent:
    """Audit puis issue d'une ouverture : sans eux, elle ne part pas."""
    event = event_of(db, EntryOutcome.ISSUED, order.intent_id, order.account_ref, command_id=str(order.command_id))
    outcomes(db).record(order.intent_id, EntryOutcome.ISSUED, event, command_id=order.command_id)
    return event


def refused_outcome(
    db: PgTestDatabase, intent_id: UUID, outcome: EntryOutcome, event: AuditEvent, *, command_id: UUID | None = None
) -> OutcomeRefusal:
    with pytest.raises(OutcomeRefusedError) as refused:
        outcomes(db).record(intent_id, outcome, event, command_id=command_id)
    return refused.value.refusal
