"""Port des notifications d'ordre (tâche 4.11, E1 à E5).

Le producteur, la passerelle d'exécution, appelle ``OrderNotifier.notify`` à chaque transition d'une commande : ordre
transmis, exécuté en tout ou en partie, non exécuté, issue incertaine (ouverture, rappel, issue fixée), stop serveur
vérifié ou non. Le port vit dans le noyau pour qu'aucun paquet producteur n'ait à importer ``traderia.notify`` ; il
ne touche aucun contrat figé et ne demande aucune migration (arbitrage Q1, voie de la poussée).

L'événement ne porte que des valeurs en liste fermée : sorte, identifiant de commande, instant UTC, mode, provenance,
statut, code de retour numérique. Ni prix, ni volume, ni ticket, ni identité de compte, ni ``broker_comment`` (texte
libre du courtier, jamais repris). Un message ne dit que ce qui est établi :

- une transmission n'est pas une exécution ;
- une issue incertaine (``UNKNOWN``) ne dit ni exécutée ni non exécutée ; son rappel cesse sur une relecture ou une
  décision du propriétaire, jamais sur un délai (c'est au producteur de cesser de l'émettre) ;
- une absence de trace (``NO_TRACE``) n'est jamais une preuve de non-transmission : elle reste incertaine jusqu'à la
  décision du propriétaire ;
- un stop serveur n'est « vérifié » qu'après une relecture qui montre le stop demandé.

Une implémentation de ``notify`` ne lève pas pour une panne de son canal et ne bloque pas la chaîne d'ordre : une
notification manquée ne change jamais l'issue d'une commande.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final, Protocol, runtime_checkable
from uuid import UUID

from .contracts.enums import CommandStatus, DataOrigin, TradingMode, execution_origin_allowed
from .ids import order_comment

RETCODE_MAX: Final = 99_999
"""Borne du code de retour affiché : les codes du terminal tiennent en cinq chiffres."""


class OrderEventKind(StrEnum):
    TRANSMITTED = "TRANSMITTED"  # E1 : commande transmise (SENT), exécution non établie
    FILLED = "FILLED"  # E2 : rapport d'exécution complète
    PARTIALLY_FILLED = "PARTIALLY_FILLED"  # E2 : rapport d'exécution partielle
    NOT_EXECUTED = "NOT_EXECUTED"  # E3 : REJECTED, FAILED, CANCELLED ou EXPIRED
    OUTCOME_UNKNOWN = "OUTCOME_UNKNOWN"  # E4 : ouverture d'une issue incertaine
    OUTCOME_STILL_UNKNOWN = "OUTCOME_STILL_UNKNOWN"  # E4 : rappel tant que l'issue reste incertaine
    OUTCOME_SETTLED = "OUTCOME_SETTLED"  # E4 : issue fixée par relecture ou par décision du propriétaire
    STOP_VERIFIED = "STOP_VERIFIED"  # E5 : relecture égale au stop demandé
    STOP_UNVERIFIED = "STOP_UNVERIFIED"  # E5 : aucune relecture n'a montré le stop demandé


class CommandKind(StrEnum):
    ORDER = "ORDER"  # OrderCommand
    MANAGEMENT = "MANAGEMENT"  # ManagementCommand (stop, fermeture, annulation)


class SettledBy(StrEnum):
    BROKER_READ = "BROKER_READ"  # relecture des ordres, exécutions ou positions
    OWNER_DECISION = "OWNER_DECISION"  # décision consignée du propriétaire (PROBABLE, AMBIGUOUS, sans trace)


NOT_EXECUTED_STATUSES: Final = frozenset(
    {CommandStatus.REJECTED, CommandStatus.FAILED, CommandStatus.CANCELLED, CommandStatus.EXPIRED}
)
SETTLED_STATUSES: Final = frozenset(
    {CommandStatus.SENT, CommandStatus.FILLED, CommandStatus.PARTIALLY_FILLED} | NOT_EXECUTED_STATUSES
)
"""Issues qu'une relecture ou une décision peut fixer. ``SENT`` : transmise, rien d'exécuté (ordre en attente) ou
commande de gestion constatée (stop déplacé, annulation faite)."""


def _check_utc(at: datetime, name: str) -> None:
    offset = at.utcoffset()
    if offset is None or offset != timedelta(0):
        raise ValueError(f"événement d'ordre : {name} en UTC à fuseau explicite obligatoire")


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderEvent:
    """Une transition de commande à notifier. Les champs inutiles à sa sorte restent ``None`` ; toute incohérence est
    refusée à la construction."""

    kind: OrderEventKind
    command_id: UUID
    command_kind: CommandKind
    occurred_at: datetime
    mode: TradingMode
    data_origin: DataOrigin
    status: CommandStatus | None = None  # NOT_EXECUTED et OUTCOME_SETTLED seulement
    broker_retcode: int | None = None  # NOT_EXECUTED seulement, facultatif
    settled_by: SettledBy | None = None  # OUTCOME_SETTLED seulement
    unknown_since: datetime | None = None  # OUTCOME_STILL_UNKNOWN seulement

    def __post_init__(self) -> None:
        _check_utc(self.occurred_at, "l'instant")
        if not execution_origin_allowed(self.mode, self.data_origin):
            raise ValueError("événement d'ordre : provenance incohérente avec le mode")
        self._check_status()
        self._check_retcode()
        if (self.settled_by is None) is (self.kind is OrderEventKind.OUTCOME_SETTLED):
            raise ValueError("événement d'ordre : seule une issue fixée dit comment elle a été établie")
        self._check_since()

    def _check_status(self) -> None:
        allowed = {
            OrderEventKind.NOT_EXECUTED: NOT_EXECUTED_STATUSES,
            OrderEventKind.OUTCOME_SETTLED: SETTLED_STATUSES,
        }.get(self.kind)
        if allowed is None:
            if self.status is not None:
                raise ValueError(f"événement d'ordre {self.kind.value} : aucun statut")
        elif self.status not in allowed:
            raise ValueError(f"événement d'ordre {self.kind.value} : statut hors de la liste admise")

    def _check_retcode(self) -> None:
        code = self.broker_retcode
        if code is None:
            return
        if self.kind is not OrderEventKind.NOT_EXECUTED:
            raise ValueError("événement d'ordre : un code de retour accompagne une non-exécution seulement")
        if isinstance(code, bool) or not isinstance(code, int) or not 0 <= code <= RETCODE_MAX:
            raise ValueError(f"événement d'ordre : code de retour entier de 0 à {RETCODE_MAX}")

    def _check_since(self) -> None:
        since = self.unknown_since
        if self.kind is not OrderEventKind.OUTCOME_STILL_UNKNOWN:
            if since is not None:
                raise ValueError("événement d'ordre : « depuis » appartient au rappel d'une issue incertaine")
            return
        if since is None:
            raise ValueError("événement d'ordre : un rappel dit depuis quand l'issue est incertaine")
        _check_utc(since, "« depuis »")
        if since > self.occurred_at:
            raise ValueError("événement d'ordre : « depuis » ne suit pas l'instant du rappel")

    @property
    def reference(self) -> str:
        """Référence courte, celle du commentaire posé sur l'ordre chez le courtier : sans valeur sensible."""
        return order_comment(self.command_id)

    @property
    def dedup_key(self) -> str:
        """Une même transition d'une même commande partage sa clé ; les rappels d'une commande aussi."""
        status = f":{self.status.value}" if self.status is not None else ""
        return f"order:{self.reference}:{self.kind.value}{status}"


@runtime_checkable
class OrderNotifier(Protocol):
    """Reçoit chaque transition de commande. Ne lève pas pour une panne de son canal ; ne bloque pas la chaîne."""

    def notify(self, event: OrderEvent) -> None: ...


@dataclass(slots=True)
class RecordingOrderNotifier:
    """Version de test du port : garde chaque événement, dans l'ordre, sans rien envoyer."""

    events: list[OrderEvent] = field(default_factory=list)

    def notify(self, event: OrderEvent) -> None:
        self.events.append(event)


__all__ = [
    "NOT_EXECUTED_STATUSES",
    "RETCODE_MAX",
    "SETTLED_STATUSES",
    "CommandKind",
    "OrderEvent",
    "OrderEventKind",
    "OrderNotifier",
    "RecordingOrderNotifier",
    "SettledBy",
]
