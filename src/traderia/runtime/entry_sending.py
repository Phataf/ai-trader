"""Le pas « intention » du service simulé : réclamer, juger, signer, envoyer, acquitter (ADR 0044).

Adaptation seulement : aucun seuil, aucun refus propre à ce module. Le jugement refuse un compte inattendu ou un fait
manquant ; l'émetteur refuse tout le reste avant de signer, l'écrit à l'audit et garantit qu'une intention ne donne
jamais deux commandes.

- **Non jugée, refusée, déjà servie** : rien n'est envoyé, et l'intention est acquittée. Elle ne revient pas : un prix
  de la minute d'avant ne vaut plus.
- **Ouverture non auditée** (``OpeningNotAuditedError``) : la commande est écrite mais n'est jamais rendue ici, donc
  jamais envoyée. L'intention est acquittée ; aucun nouvel essai. La commande retient les autres entrées du compte
  jusqu'à ce que le balayage l'écrive échue.
- **Base, signature ou contrat en échec pendant l'émission** : écrite ou non, on ne le sait pas. Rien n'est envoyé et le
  message revient ; l'unicité de l'intention refuse alors une seconde commande.
- **Message illisible** : rendu en échec, jamais jugé ; la file le met de côté après ses essais.
- **Acquittement en échec** : dit, sans plus. Le message reviendra et sera refusé comme déjà servi.
- **Ce que la boucle en apprend** (``Intake``) : ``TAKEN`` pour une intention menée au bout, refus compris ; ``EMPTY``
  pour une file vide ; ``FAILED`` pour une file injoignable, un message illisible, une émission ou un acquittement en
  échec. Ce dernier cas dégrade le passage : une file injoignable ne passe jamais pour une file vide.
- Une erreur de l'envoi remonte à la boucle.

Les journaux ne portent que le compte, des identifiants, des codes et des types d'erreur.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Final, Protocol

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from traderia.control.commands import CommandRefusedError
from traderia.control.issuance import OpeningNotAuditedError
from traderia.control_service.loop import Intake
from traderia.control_service.outcomes import Judgement, NotJudged
from traderia.core.contracts import ComplianceDecision, OrderCommand, RiskDecision, TradeIntent
from traderia.core.ports import Clock
from traderia.core.signing import SignatureError
from traderia.observability.logging import get_logger
from traderia.storage.db.queues import Message, QueueError

_log = get_logger(__name__)

_QUEUE_ERRORS: Final[tuple[type[Exception], ...]] = (QueueError, SQLAlchemyError)
_ISSUE_ERRORS: Final[tuple[type[Exception], ...]] = (SignatureError, ValidationError, SQLAlchemyError)


class IntentQueue(Protocol):
    def claim(self, worker: str, *, limit: int = 1) -> list[Message]: ...

    def ack(self, message: Message) -> None: ...

    def fail(self, message: Message, error: str, *, retry_after: timedelta | None = None) -> bool: ...


class EntryIssuing(Protocol):
    def issue(
        self, *, intent: TradeIntent, risk: RiskDecision, compliance: ComplianceDecision, now: datetime
    ) -> OrderCommand: ...


class SignedEntrySender:
    """``take_intent`` de la boucle : une intention, un jugement, au plus une commande signée."""

    def __init__(
        self,
        *,
        account_ref: str,
        queue: IntentQueue,
        worker: str,
        judge: Callable[[TradeIntent], Judgement],
        issuer: EntryIssuing,
        send: Callable[[OrderCommand], object],
        clock: Clock,
    ) -> None:
        self._ref = account_ref
        self._queue = queue
        self._worker = worker
        self._judge = judge
        self._issuer = issuer
        self._send = send
        self._clock = clock

    def take(self) -> Intake:
        try:
            claimed = self._queue.claim(self._worker, limit=1)
        except _QUEUE_ERRORS as error:
            _log.error("runtime.intents_unreachable", account_ref=self._ref, error_type=type(error).__name__)
            return Intake.FAILED
        if not claimed:
            return Intake.EMPTY
        message = claimed[0]
        wanted = self._read(message)
        if wanted is None:
            self._give_back(message, "message illisible")
            return Intake.FAILED
        try:
            command = self._signed(wanted)
        except _ISSUE_ERRORS as error:
            _log.critical(
                "runtime.entry_signing_failed",
                account_ref=self._ref,
                intent_id=str(wanted.intent_id),
                error_type=type(error).__name__,
            )
            self._give_back(message, f"émission en échec : {type(error).__name__}")
            return Intake.FAILED
        if command is not None:
            self._send(command)
        return Intake.TAKEN if self._acknowledged(message) else Intake.FAILED

    def _read(self, message: Message) -> TradeIntent | None:
        try:
            wanted = TradeIntent.model_validate(message.body)
        except ValidationError:
            wanted = None
        if wanted is None or str(wanted.intent_id) != message.dedup_key:
            _log.error("runtime.intent_unreadable", account_ref=self._ref, message_id=message.message_id)
            return None
        return wanted

    def _signed(self, wanted: TradeIntent) -> OrderCommand | None:
        judged = self._judge(wanted)
        if isinstance(judged, NotJudged):
            return None
        try:
            return self._issuer.issue(
                intent=wanted, risk=judged.risk, compliance=judged.compliance, now=self._clock.now()
            )
        except (CommandRefusedError, OpeningNotAuditedError):  # déjà journalisés par l'émetteur, qui les audite
            return None

    def _acknowledged(self, message: Message) -> bool:
        try:
            self._queue.ack(message)
        except _QUEUE_ERRORS as error:
            self._tell_queue(message, error)
            return False
        return True

    def _give_back(self, message: Message, why: str) -> None:
        try:
            self._queue.fail(message, why)
        except _QUEUE_ERRORS as error:
            self._tell_queue(message, error)

    def _tell_queue(self, message: Message, error: Exception) -> None:
        _log.warning(
            "runtime.intent_not_settled",
            account_ref=self._ref,
            message_id=message.message_id,
            error_type=type(error).__name__,
        )


__all__ = ["EntryIssuing", "IntentQueue", "SignedEntrySender"]
