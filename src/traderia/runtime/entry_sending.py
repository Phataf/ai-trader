"""Le pas « intention » du service simulé : réclamer, juger, signer, envoyer, acquitter (ADR 0044).

Adaptation seulement : aucun seuil, aucun refus propre à ce module. Le jugement refuse un compte inattendu ou un fait
manquant ; l'émetteur refuse tout le reste avant de signer, l'écrit à l'audit et garantit qu'une intention ne donne
jamais deux commandes.

- **Déjà servie** : une intention qui a une commande ou une issue est acquittée sans être rejugée.
- **Non jugée, refusée** : rien n'est envoyé. L'intention est acquittée **après** l'écriture de son audit et de son
  issue ; elle ne revient pas, car un prix de la minute d'avant ne vaut plus. Si cette écriture échoue, elle reste
  due : aucune autre intention n'est réclamée, et la même trace est réessayée avec le même jugement (``settle``).
- **Décisions d'une autre intention, ou autre compte** : rien n'est signé ; l'issue est « non jugée ».
- **Ouverture sans sa preuve** (``OpeningNotAuditedError``) : la commande est écrite mais n'est jamais rendue ici, donc
  jamais envoyée. L'intention est acquittée ; aucun nouvel essai. La commande retient les autres entrées du compte
  jusqu'à ce que le balayage l'écrive échue.
- **Base, signature ou contrat en échec pendant l'émission** : écrite ou non, on ne le sait pas. Rien n'est envoyé et le
  message revient ; l'unicité de l'intention refuse alors une seconde commande.
- **Message illisible** : rendu en échec, jamais jugé ; la file le met de côté après ses essais.
- **Acquittement en échec** : dit, sans plus. Le message reviendra et sera acquitté comme déjà servi.
- **Intention perdue** : échue sans commande ni issue, elle est inscrite ``LOST`` au démarrage, puis à chaque période,
  par ``SWEEP_LIMIT`` au plus en un appel.
  Tant que cette écriture échoue, aucune intention n'est réclamée. Une trace encore due s'écrit d'abord, avant le
  balayage.
- **Trace que la base refuse** : due tant que la base garde l'intention vivante et sans issue pour ce compte. L'échéance
  est celle de la base, jamais celle du message : un message abîmé ne bloque donc pas le compte sans fin. Une fois
  l'intention échue, sa perte s'inscrit aussitôt, sans attendre la période du balayage. Limite : si l'horloge de la
  base retarde, l'intention n'y est pas encore échue ; la base refuse alors chaque ouverture jusqu'à ce qu'elle le soit.
- **Ce que la boucle en apprend** (``Intake``) : ``TAKEN`` pour une intention menée au bout, refus compris ; ``EMPTY``
  pour une file vide ; ``FAILED`` pour une file injoignable, un message illisible, une émission ou un acquittement en
  échec. Ce dernier cas dégrade le passage : une file injoignable ne passe jamais pour une file vide.
- Une erreur de l'envoi remonte à la boucle.

Les journaux ne portent que le compte, des identifiants, des codes et des types d'erreur.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Final, Protocol
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError

from traderia.control.commands import CommandRefusedError
from traderia.control.entry_proofs import SWEEP_LIMIT, EntryProofs, OwedProof
from traderia.control.issuance import OpeningNotAuditedError
from traderia.control_service.loop import Intake
from traderia.control_service.outcomes import Judged, Judgement, NotJudged, NotJudgedCode
from traderia.core.contracts import ComplianceDecision, OrderCommand, RiskDecision, TradeIntent
from traderia.core.ports import Clock
from traderia.core.signing import SignatureError
from traderia.observability.logging import get_logger
from traderia.storage.db.entry_outcomes import EntryOutcomeError, OutcomeRefusedError
from traderia.storage.db.queues import Message, QueueError

_log = get_logger(__name__)

_QUEUE_ERRORS: Final[tuple[type[Exception], ...]] = (QueueError, SQLAlchemyError)
_ISSUE_ERRORS: Final[tuple[type[Exception], ...]] = (SignatureError, ValidationError, SQLAlchemyError)


def read_intent(dedup_key: str, body: Mapping[str, Any]) -> TradeIntent | None:
    """L'intention d'un message ; ``None`` : illisible, ou rangée sous la clé d'une autre."""
    try:
        wanted = TradeIntent.model_validate(body)
    except ValidationError:
        return None
    return wanted if str(wanted.intent_id) == dedup_key else None


class IntentQueue(Protocol):
    def claim(self, worker: str, *, limit: int = 1) -> list[Message]: ...

    def ack(self, message: Message) -> None: ...

    def fail(self, message: Message, error: str, *, retry_after: timedelta | None = None) -> bool: ...


class EntryIssuing(Protocol):
    def issue(
        self, *, intent: TradeIntent, risk: RiskDecision, compliance: ComplianceDecision, now: datetime
    ) -> OrderCommand: ...


@dataclass(frozen=True, slots=True)
class _Owed:
    proof: OwedProof
    message: Message


class SignedEntrySender:
    """``take_intent`` de la boucle : une intention, un jugement, au plus une commande signée. ``settle`` s'appelle
    aussi seul, à un passage qui ne réclame rien : une trace due n'attend ni un prix, ni une intention."""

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
        proofs: EntryProofs,
        sweep_period: timedelta,
    ) -> None:
        self._ref = account_ref
        self._queue = queue
        self._worker = worker
        self._judge = judge
        self._issuer = issuer
        self._send = send
        self._clock = clock
        self._proofs = proofs
        self._sweep_period = sweep_period
        self._swept_at: datetime | None = None  # dernier balayage réussi
        self._owed: _Owed | None = None
        self._losses: dict[UUID, OwedProof] = {}  # pertes dont l'écriture a commencé

    def take(self) -> Intake:
        if not self.settle():
            return Intake.FAILED
        try:
            claimed = self._queue.claim(self._worker, limit=1)
        except _QUEUE_ERRORS as error:
            _log.error("runtime.intents_unreachable", account_ref=self._ref, error_type=type(error).__name__)
            return Intake.FAILED
        return self._treated(claimed[0]) if claimed else Intake.EMPTY

    def _treated(self, message: Message) -> Intake:
        wanted = self._read(message)
        if wanted is None:
            return self._returned(message, "message illisible")
        try:
            command = None if self._proofs.settled(wanted.intent_id) else self._signed(wanted)
        except EntryOutcomeError as error:
            self._tell_proof("runtime.entry_outcome_unread", wanted.intent_id, error)
            return self._returned(message, "issue illisible")
        except _ISSUE_ERRORS as error:
            self._tell_proof("runtime.entry_signing_failed", wanted.intent_id, error)
            return self._returned(message, f"émission en échec : {type(error).__name__}")
        if isinstance(command, OwedProof):
            self._owed = _Owed(command, message)
            return Intake.TAKEN if self._pay() else Intake.FAILED
        if command is not None:
            self._send(command)
        return Intake.TAKEN if self._acknowledged(message) else Intake.FAILED

    # --- traces dues

    def settle(self) -> bool:
        """Écrit la trace due, puis inscrit les intentions perdues. ``False`` : une trace manque encore, et aucune
        intention ne doit être réclamée."""
        return self._pay() and self._sweep()

    def _pay(self) -> bool:
        """``True`` si plus rien n'est dû. Un acquittement en échec rend ``False`` une fois : le message reviendra
        comme déjà servi."""
        owed = self._owed
        if owed is None:
            return True
        try:
            owed.proof.write()
        except Exception as error:  # signalé, jamais silencieux : l'audit et la base échouent de plusieurs façons
            self._tell_proof("runtime.entry_proof_not_written", owed.proof.intent_id, error)
            if not isinstance(error, OutcomeRefusedError) or self._still_awaited(owed.proof.intent_id):
                return False
            self._swept_at = None  # échue, sa perte s'inscrit avant toute autre intention
        self._owed = None
        return self._acknowledged(owed.message)

    def _still_awaited(self, intent_id: UUID) -> bool:
        try:
            return self._proofs.awaited(intent_id)
        except EntryOutcomeError as error:  # illisible : la trace reste due
            self._tell_proof("runtime.entry_outcome_unread", intent_id, error)
            return True

    def _sweep(self) -> bool:
        now = self._clock.now()
        if self._swept_at is not None and timedelta(0) <= now - self._swept_at < self._sweep_period:
            return True
        try:
            overdue = self._proofs.overdue()
            for lost in overdue[:SWEEP_LIMIT]:
                loss = self._losses.setdefault(lost.intent_id, self._proofs.loss(lost))
                loss.write()
                del self._losses[lost.intent_id]
        except Exception as error:  # signalé, jamais silencieux : même raison
            _log.critical("runtime.lost_intents_not_recorded", account_ref=self._ref, error_type=type(error).__name__)
            return False
        if len(overdue) > SWEEP_LIMIT:
            _log.warning("runtime.lost_intents_left", account_ref=self._ref, count=len(overdue) - SWEEP_LIMIT)
            return False
        self._swept_at = now
        return True

    def _tell_proof(self, event: str, intent_id: UUID, error: Exception) -> None:
        _log.critical(event, account_ref=self._ref, intent_id=str(intent_id), error_type=type(error).__name__)

    def _read(self, message: Message) -> TradeIntent | None:
        wanted = read_intent(message.dedup_key, message.body)
        if wanted is None:
            _log.error("runtime.intent_unreadable", account_ref=self._ref, message_id=message.message_id)
        return wanted

    def _signed(self, wanted: TradeIntent) -> OrderCommand | OwedProof | None:
        """La commande à envoyer, la trace due d'une intention sans ouverture, ou ``None`` : ouverture retenue."""
        judged = self._judge(wanted)
        if isinstance(judged, NotJudged):
            return self._proofs.not_judged(wanted, judged.code, judged.cause)
        if not self._concerns(wanted, judged):
            return self._proofs.not_judged(wanted, NotJudgedCode.DECISIONS_MISMATCH, None)
        try:
            return self._issuer.issue(
                intent=wanted, risk=judged.risk, compliance=judged.compliance, now=self._clock.now()
            )
        except CommandRefusedError as refusal:  # déjà journalisé par l'émetteur
            return self._proofs.refusal(wanted, judged.risk, judged.compliance, refusal)
        except OpeningNotAuditedError:  # déjà journalisée ; rien n'est réessayé
            return None

    def _concerns(self, wanted: TradeIntent, judged: Judged) -> bool:
        return {judged.risk.intent_id, judged.compliance.intent_id} == {wanted.intent_id} and {
            wanted.account_ref,
            judged.account_ref,
        } == {self._ref}

    def _acknowledged(self, message: Message) -> bool:
        try:
            self._queue.ack(message)
        except _QUEUE_ERRORS as error:
            self._tell_queue(message, error)
            return False
        return True

    def _returned(self, message: Message, why: str) -> Intake:
        try:
            self._queue.fail(message, why)
        except _QUEUE_ERRORS as error:
            self._tell_queue(message, error)
        return Intake.FAILED

    def _tell_queue(self, message: Message, error: Exception) -> None:
        _log.warning(
            "runtime.intent_not_settled",
            account_ref=self._ref,
            message_id=message.message_id,
            error_type=type(error).__name__,
        )


__all__ = ["EntryIssuing", "IntentQueue", "SignedEntrySender", "read_intent"]
