"""Émission des commandes signées (jalon 1.6, incrément 3, partie base) : usage unique et anti-rejeu.

Une commande n'est émise que si :

- l'assemblage pur l'accepte (``assemble_order_command``) ;
- l'intention est celle que son auteur a enregistrée, à l'identique (``trade_intents``) ;
- ni l'intention ni l'une des deux décisions n'ont déjà servi à une commande (``order_commands``).

Les décisions et la commande s'écrivent dans une seule transaction par le magasin des contrats
(``storage/db/records.py``), sur les tables en ajout seul de la migration 0001 : tout ou rien, aucun registre
concurrent. L'unicité de ``order_commands.intent_id`` en base tranche entre deux émetteurs simultanés : le second
reçoit ``CommandReplayError`` et rien de lui ne reste.

Tout refus est auditable : un événement ``ORDER`` / ``order_command.refused`` est ajouté au journal d'audit chaîné,
hors de la transaction d'émission, avec le motif, l'intention et les décisions. Il ne crée aucune commande et ne
touche ni ``commands``, ni ``order_commands``.

Refus à l'assemblage : les deux décisions s'enregistrent aussi, ensemble, dans une transaction à part, pour que la
règle qui a refusé se relise. C'est au mieux, comme l'audit : un échec est journalisé et le refus reste un refus. Rien
ne s'écrit sous une intention absente, modifiée ou déjà commandée, ni pour une autre intention ou un autre compte. Une
décision enregistrée sans commande ne consomme rien : l'anti-rejeu, le registre et l'historique des intentions partent
tous de ``order_commands``. Son statut peut être « approuvé » quand le refus vient d'ailleurs (intention échue,
décision périmée) : le motif est dans l'audit. Les autres refus (intention non enregistrée, rejeu, conflit)
n'enregistrent aucune décision. L'issue d'un refus n'est pas écrite ici : elle reste due tant que sa trace n'est
pas entière (``entry_proofs``).

Toute émission réussie l'est aussi : un événement ``ORDER`` / ``order_command.issued`` suit la transaction validée,
avec les seuls identifiants (commande, décisions, compte, mode, clé), sans contenu signé ni texte libre. L'issue
``ISSUED`` de l'intention suit cet événement : sans elle, la base ne laisse pas partir l'ouverture. Si l'audit ou
l'issue échoue, la commande est écrite mais n'est **jamais rendue** à l'appelant, donc jamais remise à la
passerelle (décision du propriétaire) : ``OpeningNotAuditedError``, un journal critique, aucune nouvelle tentative. Son
intention est consommée ; la commande expire sans partir. Une sortie, elle, n'attend jamais l'audit
(``exit_issuance``).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError

from traderia.control.commands import (
    AccountBinding,
    CommandRefusedError,
    CommandSettings,
    assemble_order_command,
)
from traderia.control.keys import HmacKeyRing
from traderia.core.contracts import AuditEvent, ComplianceDecision, OrderCommand, RiskDecision, TradeIntent
from traderia.core.ids import uuid7
from traderia.observability.logging import get_logger
from traderia.storage.audit import AuditLog
from traderia.storage.db.entry_outcomes import EntryOutcome
from traderia.storage.db.records import ContractStore, RecordConflictError

_log = get_logger(__name__)


class CommandReplayError(CommandRefusedError):
    """L'intention ou l'une de ses décisions a déjà servi à une commande : aucune seconde commande."""


class OpeningNotAuditedError(RuntimeError):
    """Ouverture écrite, mais dont l'audit a échoué : elle ne part pas. Ce n'est pas un refus, la commande existe."""


class OutcomeWriter(Protocol):
    def record(
        self, intent_id: UUID, outcome: EntryOutcome, event: AuditEvent, *, command_id: UUID | None = None
    ) -> None: ...


def refusal_payload(
    reason: str,
    refusal: CommandRefusedError,
    intent: TradeIntent,
    risk: RiskDecision,
    compliance: ComplianceDecision,
) -> dict[str, Any]:
    """Charge de ``order_command.refused`` : la même au premier essai et à la reprise."""
    return {
        "reason": reason,
        "detail": str(refusal),
        "account_ref": intent.account_ref,
        "mode": intent.mode.value,
        "risk_decision_id": str(risk.decision_id),
        "compliance_decision_id": str(compliance.decision_id),
    }


class CommandIssuer:
    """Émetteur du service de contrôle ; ``engine`` porte le rôle ``tia_control``. Sans ``outcomes``, aucune issue n'est
    écrite : la base retient alors chaque ouverture."""

    def __init__(
        self,
        engine: Engine,
        *,
        audit: AuditLog,
        keyring: HmacKeyRing,
        binding: AccountBinding,
        settings: CommandSettings,
        command_id_factory: Callable[[], UUID] = uuid7,
        outcomes: OutcomeWriter | None = None,
    ) -> None:
        self._engine = engine
        self._store = ContractStore(engine)
        self._audit = audit
        self._keyring = keyring
        self._binding = binding
        self._settings = settings
        self._command_id_factory = command_id_factory
        self._outcomes = outcomes

    def issue(
        self, *, intent: TradeIntent, risk: RiskDecision, compliance: ComplianceDecision, now: datetime
    ) -> OrderCommand:
        try:
            command = assemble_order_command(
                intent=intent,
                risk=risk,
                compliance=compliance,
                binding=self._binding,
                keyring=self._keyring,
                now=now,
                settings=self._settings,
                command_id_factory=self._command_id_factory,
            )
        except CommandRefusedError as refusal:
            self._refused("assembly", refusal, intent, risk, compliance)
            self._keep_refused(intent, risk, compliance)
            raise
        recorded = self._store.get(TradeIntent, intent_id=intent.intent_id)  # ajout seul : jamais modifiée
        if recorded != intent:
            unrecorded = CommandRefusedError("intention non enregistrée par son auteur, ou modifiée depuis")
            self._refused("intent_not_recorded", unrecorded, intent, risk, compliance)
            raise unrecorded
        try:
            with self._engine.begin() as tx:
                used_by = self._store.command_using(
                    intent_id=intent.intent_id,
                    risk_decision_id=risk.decision_id,
                    compliance_decision_id=compliance.decision_id,
                    connection=tx,
                )
                if used_by is not None:
                    raise CommandReplayError(f"intention ou décision déjà consommée par la commande {used_by}")
                for item in (risk, compliance, command):
                    self._store.put(item, connection=tx)
        except CommandReplayError as replay:
            self._refused("replay", replay, intent, risk, compliance)
            raise
        except IntegrityError as error:  # émetteur concurrent : l'unicité en base a tranché
            concurrent = CommandReplayError("intention déjà consommée par une commande concurrente")
            self._refused("replay", concurrent, intent, risk, compliance)
            raise concurrent from error
        except RecordConflictError as error:
            conflict = CommandRefusedError(f"décision déjà enregistrée avec un autre contenu : {error}")
            self._refused("decision_conflict", conflict, intent, risk, compliance)
            raise conflict from error
        _log.info(
            "order_command_issued",
            command_id=str(command.command_id),
            intent_id=str(intent.intent_id),
            account_ref=intent.account_ref,
            key_id=command.key_id,
        )
        self._issued(command, intent)
        return command

    def _issued(self, command: OrderCommand, intent: TradeIntent) -> None:
        """Trace l'émission dans l'audit chaîné, puis écrit l'issue, une seule fois ; un échec retient la commande."""
        failure = ""
        try:
            event = self._audit.record(
                "ORDER",
                "order_command.issued",
                subject_id=str(intent.intent_id),
                payload={
                    "command_id": str(command.command_id),
                    "account_ref": command.account_ref,
                    "mode": command.mode.value,
                    "risk_decision_id": str(command.risk_decision_id),
                    "compliance_decision_id": str(command.compliance_decision_id),
                    "key_id": command.key_id,
                },
            )
            if self._outcomes is not None:
                self._outcomes.record(intent.intent_id, EntryOutcome.ISSUED, event, command_id=command.command_id)
        except Exception as error:  # signalé ci-dessous, jamais silencieux
            failure = type(error).__name__
        if not failure:
            return
        _log.critical(
            "order_command_issue_audit_failed",
            command_id=str(command.command_id),
            intent_id=str(intent.intent_id),
            account_ref=intent.account_ref,
            error_type=failure,
        )
        # levée hors du bloc ``except`` : la cause, dont le texte peut venir de la base, n'est pas rattachée
        raise OpeningNotAuditedError(f"ouverture {command.command_id} : audit en échec, commande retenue")

    def _refused(
        self,
        reason: str,
        refusal: CommandRefusedError,
        intent: TradeIntent,
        risk: RiskDecision,
        compliance: ComplianceDecision,
    ) -> None:
        """Trace le refus (journal et audit chaîné) ; un échec de l'audit est signalé et le refus reste un refus."""
        refusal.reason = reason
        _log.warning(
            "order_command_refused", reason=reason, intent_id=str(intent.intent_id), account_ref=intent.account_ref
        )
        try:
            refusal.event = self._audit.record(
                "ORDER",
                "order_command.refused",
                subject_id=str(intent.intent_id),
                payload=refusal_payload(reason, refusal, intent, risk, compliance),
            )
        except Exception as error:  # signalé ci-dessous, jamais silencieux ; le refus est levé quoi qu'il arrive
            _log.error("order_command_refusal_audit_failed", reason=reason, error_type=type(error).__name__)

    def keep_decisions(self, intent: TradeIntent, risk: RiskDecision, compliance: ComplianceDecision) -> None:
        """Enregistre les deux décisions d'un refus d'assemblage, ou aucune ; les mêmes, revues, n'ajoutent rien. Une
        panne remonte."""
        if (
            intent.account_ref != self._binding.account_ref
            or risk.intent_id != intent.intent_id
            or compliance.intent_id != intent.intent_id
        ):
            return
        if self._store.get(TradeIntent, intent_id=intent.intent_id) != intent:
            return
        with self._engine.begin() as tx:
            used_by = self._store.command_using(
                intent_id=intent.intent_id,
                risk_decision_id=risk.decision_id,
                compliance_decision_id=compliance.decision_id,
                connection=tx,
            )
            if used_by is not None:
                return
            self._store.put(risk, connection=tx)
            self._store.put(compliance, connection=tx)

    def _keep_refused(self, intent: TradeIntent, risk: RiskDecision, compliance: ComplianceDecision) -> None:
        """Au mieux, pendant l'émission : un échec se dit, et les décisions restent dues."""
        try:
            self.keep_decisions(intent, risk, compliance)
        except Exception as error:  # signalé ci-dessous, jamais silencieux ; le refus est levé quoi qu'il arrive
            _log.error(
                "order_command_refused_decisions_not_stored",
                intent_id=str(intent.intent_id),
                account_ref=intent.account_ref,
                error_type=type(error).__name__,
            )
