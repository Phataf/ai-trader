"""La trace due d'une intention d'entrée qui ne donne pas d'ouverture : l'événement d'audit, puis l'issue.

Chaque trace est un objet (``OwedProof``) qui sait où il en est. Réécrite après une panne, elle reprend là où elle
s'était arrêtée : un événement d'audit écrit n'est pas réécrit dans le même processus, et l'issue se rappelle sans
dommage. L'audit peut porter un second événement dans trois cas : la réponse de sa première écriture s'est perdue ; un
redémarrage a fait rejuger l'intention, ou l'a trouvée échue ; la base a refusé l'issue pour de bon, et la perte s'écrit
à sa place. L'issue, elle, reste unique.

Trois réponses de la base closent une trace sans rien écrire, car rien ne reste dû : intention absente de la base,
ouverture déjà signée, autre issue déjà écrite. Tout autre refus reste dû.

Une ouverture n'est pas ici : l'émetteur écrit lui-même son audit et son issue, une seule fois (``issuance``).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from enum import StrEnum
from typing import Any, Final, Protocol
from uuid import UUID

from traderia.control.commands import CommandRefusedError
from traderia.control.issuance import OutcomeWriter, refusal_payload
from traderia.core.contracts import AuditEvent, ComplianceDecision, RiskDecision, TradeIntent
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger
from traderia.storage.audit import AuditLog
from traderia.storage.db.entry_outcomes import (
    EntryOutcome,
    EntryOutcomeError,
    OpenIntent,
    OutcomeRefusal,
    OutcomeRefusedError,
)

_log = get_logger(__name__)

ASSEMBLY: Final = "assembly"
SWEEP_LIMIT: Final = 20
"""Pertes inscrites au plus en un appel : une sortie n'attend jamais une longue liste."""
_NOTHING_DUE: Final = frozenset(
    {OutcomeRefusal.UNKNOWN_INTENT, OutcomeRefusal.COMMAND_EXISTS, OutcomeRefusal.OUTCOME_FIXED}
)


class OutcomeStore(OutcomeWriter, Protocol):
    def settled(self, intent_id: UUID) -> bool: ...

    def unresolved(
        self, account_ref: str, *, expired_at: datetime | None = None, created_before: datetime | None = None
    ) -> tuple[OpenIntent, ...]: ...


class OwedProof:
    def __init__(
        self,
        intent_id: UUID,
        outcome: EntryOutcome,
        outcomes: OutcomeStore,
        *,
        audit: Callable[[], AuditEvent],
        event: AuditEvent | None = None,
        keep: Callable[[], None] | None = None,
    ) -> None:
        self.intent_id, self.outcome = intent_id, outcome
        self._outcomes, self._audit, self._event, self._keep = outcomes, audit, event, keep

    def write(self) -> None:
        """Écrit ce qui manque, ou lève : la trace reste alors due."""
        if self._event is None:
            self._event = self._audit()
        if self._keep is not None:
            self._keep()
        try:
            self._outcomes.record(self.intent_id, self.outcome, self._event)
        except OutcomeRefusedError as refused:
            if refused.refusal not in _NOTHING_DUE:
                raise


class EntryProofs:
    """Prépare les traces d'un compte. ``keep`` écrit les deux décisions d'un refus d'assemblage, ou lève."""

    def __init__(
        self,
        *,
        account_ref: str,
        audit: AuditLog,
        outcomes: OutcomeStore,
        keep: Callable[[TradeIntent, RiskDecision, ComplianceDecision], None],
        clock: Clock,
    ) -> None:
        self._ref, self._audit, self._outcomes, self._keep, self._clock = account_ref, audit, outcomes, keep, clock

    def settled(self, intent_id: UUID) -> bool:
        return self._outcomes.settled(intent_id)

    def overdue(self) -> tuple[OpenIntent, ...]:
        """Intentions du compte échues sans commande ni issue."""
        return self._outcomes.unresolved(self._ref, expired_at=self._clock.now())

    def awaited(self, intent_id: UUID) -> bool:
        """La base garde cette intention pour ce compte, vivante et sans issue. L'échéance est la sienne, pas celle d'un
        message."""
        now = self._clock.now()
        waiting = self._outcomes.unresolved(self._ref)
        return any(found.intent_id == intent_id and found.expires_at > now for found in waiting)

    def waiting_before(self, instant: datetime) -> frozenset[UUID] | None:
        """Intentions créées avant cet instant, encore sans commande ni issue. ``None`` : illisibles, pas « aucune »."""
        try:
            found = self._outcomes.unresolved(self._ref, created_before=instant)
        except EntryOutcomeError as error:
            _log.error("entry_proofs.earlier_intents_unread", account_ref=self._ref, error_type=type(error).__name__)
            return None
        return frozenset(waiting.intent_id for waiting in found)

    def refusal(
        self, intent: TradeIntent, risk: RiskDecision, compliance: ComplianceDecision, refusal: CommandRefusedError
    ) -> OwedProof:
        payload = refusal_payload(refusal.reason, refusal, intent, risk, compliance)
        return OwedProof(
            intent.intent_id,
            EntryOutcome.REFUSED,
            self._outcomes,
            audit=lambda: self._write("order_command.refused", intent.intent_id, payload),
            event=refusal.event,
            keep=(lambda: self._keep(intent, risk, compliance)) if refusal.reason == ASSEMBLY else None,
        )

    def not_judged(self, intent: TradeIntent, code: StrEnum, cause: StrEnum | None) -> OwedProof:
        payload = {
            "account_ref": intent.account_ref,
            "code": code.value,
            "cause": None if cause is None else cause.value,
        }
        return OwedProof(
            intent.intent_id,
            EntryOutcome.NOT_JUDGED,
            self._outcomes,
            audit=lambda: self._write("entry_intent.not_judged", intent.intent_id, payload),
        )

    def loss(self, lost: OpenIntent) -> OwedProof:
        payload = {"account_ref": self._ref, "expires_at": lost.expires_at.isoformat()}
        return OwedProof(
            lost.intent_id,
            EntryOutcome.LOST,
            self._outcomes,
            audit=lambda: self._write("entry_intent.lost", lost.intent_id, payload),
        )

    def _write(self, action: str, intent_id: UUID, payload: dict[str, Any]) -> AuditEvent:
        return self._audit.record("ORDER", action, subject_id=str(intent_id), payload=payload)


__all__ = ["ASSEMBLY", "SWEEP_LIMIT", "EntryProofs", "OutcomeStore", "OwedProof"]
