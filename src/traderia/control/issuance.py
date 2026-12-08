"""Émission des commandes signées (jalon 1.6, incrément 3, partie base) : usage unique et anti-rejeu.

Une commande n'est émise que si :

- l'assemblage pur l'accepte (``assemble_order_command``) : sinon la base n'est ni lue ni écrite ;
- l'intention est celle que son auteur a enregistrée, à l'identique (``trade_intents``) ;
- ni l'intention ni l'une des deux décisions n'ont déjà servi à une commande (``order_commands``).

Les décisions et la commande s'écrivent dans une seule transaction par le magasin des contrats
(``storage/db/records.py``), sur les tables en ajout seul de la migration 0001 : tout ou rien, aucun registre
concurrent. L'unicité de ``order_commands.intent_id`` en base tranche entre deux émetteurs simultanés : le second
reçoit ``CommandReplayError`` et rien de lui ne reste.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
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
from traderia.core.contracts import ComplianceDecision, OrderCommand, RiskDecision, TradeIntent
from traderia.core.ids import uuid7
from traderia.observability.logging import get_logger
from traderia.storage.db.records import ContractStore, RecordConflictError

_log = get_logger(__name__)


class CommandReplayError(CommandRefusedError):
    """L'intention ou l'une de ses décisions a déjà servi à une commande : aucune seconde commande."""


class CommandIssuer:
    """Émetteur du service de contrôle ; ``engine`` porte le rôle ``tia_control``."""

    def __init__(
        self,
        engine: Engine,
        *,
        keyring: HmacKeyRing,
        binding: AccountBinding,
        settings: CommandSettings,
        command_id_factory: Callable[[], UUID] = uuid7,
    ) -> None:
        self._engine = engine
        self._store = ContractStore(engine)
        self._keyring = keyring
        self._binding = binding
        self._settings = settings
        self._command_id_factory = command_id_factory

    def issue(
        self, *, intent: TradeIntent, risk: RiskDecision, compliance: ComplianceDecision, now: datetime
    ) -> OrderCommand:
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
        recorded = self._store.get(TradeIntent, intent_id=intent.intent_id)  # ajout seul : jamais modifiée
        if recorded != intent:
            self._refused("intent_not_recorded", intent)
            raise CommandRefusedError("intention non enregistrée par son auteur, ou différente de son enregistrement")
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
        except CommandReplayError:
            self._refused("command_replay", intent)
            raise
        except IntegrityError as error:  # émetteur concurrent : l'unicité en base a tranché
            self._refused("command_replay", intent)
            raise CommandReplayError("intention déjà consommée par une commande concurrente") from error
        except RecordConflictError as error:
            self._refused("decision_conflict", intent)
            raise CommandRefusedError(f"décision déjà enregistrée avec un autre contenu : {error}") from error
        _log.info(
            "order_command_issued",
            command_id=str(command.command_id),
            intent_id=str(intent.intent_id),
            account_ref=intent.account_ref,
            key_id=command.key_id,
        )
        return command

    @staticmethod
    def _refused(reason: str, intent: TradeIntent) -> None:
        _log.warning(
            "order_command_refused", reason=reason, intent_id=str(intent.intent_id), account_ref=intent.account_ref
        )
