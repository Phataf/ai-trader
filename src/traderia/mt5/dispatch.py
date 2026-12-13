"""Machine à états d'une commande et envoi au courtier, au plus une fois (jalon 1.7.1 ; ``docs/contracts/README.md``).

Déroulement d'une commande ``PENDING`` :

1. échéance, puis arrêt d'urgence si la commande ajoute du risque (``EXPIRED``, ``CANCELLED``) ;
2. ``prepare`` : tout ce qui prend du temps (``order_check``, attente du quota), sans rien transmettre ; rend l'appel
   prêt à partir. Un échec est un refus certain (``REJECTED``) ;
3. ``SENDING`` écrit durablement, par comparaison avec l'état attendu : un seul processus peut l'obtenir ;
4. échéance, puis arrêt d'urgence relus. C'est la dernière étape avant l'appel ; un refus reste certain (``REJECTED``) ;
5. l'appel. Seuls un refus listé du courtier et ``BrokerDisconnectedError`` sont certains ; tout le reste est
   ``UNKNOWN`` et ne sera jamais renvoyé.

Une commande trouvée en ``SENDING`` au redémarrage devient ``UNKNOWN`` (``recover``). Une réduction ou une fermeture ne
lit jamais l'arrêt d'urgence : elle ne doit pas en dépendre.

**À ne brancher sur aucun adaptateur réel avant le jalon 1.7.2**, qui ajoute la signature, le ``lock_state`` publié par
le gardien et l'empreinte de sa configuration (ADR 0027). ``Mt5Broker.send`` attend aussi son quota à l'intérieur de
l'appel : cette attente devra passer dans ``prepare``, sinon l'arrêt serait relu trop tôt.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from decimal import Decimal
from types import MappingProxyType
from typing import Final, Protocol
from uuid import UUID

import structlog

from traderia.core.contracts import KillSwitchState, ManagementCommand, OrderCommand
from traderia.core.contracts.enums import CommandStatus, KillSwitchLevel, ManagementAction, OrderType
from traderia.core.ports import BrokerDisconnectedError, BrokerTradeResult, Clock, SendOutcome, TradeRetcode

from .reconcile import ReconcileStatus

_log = structlog.get_logger(__name__)

type Command = OrderCommand | ManagementCommand
type Call = Callable[[], BrokerTradeResult]

TRANSITIONS: Final[Mapping[CommandStatus, frozenset[CommandStatus]]] = MappingProxyType(
    {
        CommandStatus.PENDING: frozenset(
            {CommandStatus.SENDING, CommandStatus.EXPIRED, CommandStatus.CANCELLED, CommandStatus.REJECTED}
        ),
        CommandStatus.SENDING: frozenset(
            {
                CommandStatus.SENT,
                CommandStatus.FILLED,
                CommandStatus.PARTIALLY_FILLED,
                CommandStatus.REJECTED,
                CommandStatus.UNKNOWN,
            }
        ),
        CommandStatus.UNKNOWN: frozenset({CommandStatus.FILLED, CommandStatus.SENT, CommandStatus.FAILED}),
    }
)
"""Transitions du schéma figé ; tout état absent de la table est définitif."""

_SETTLED: Final[Mapping[ReconcileStatus, CommandStatus]] = MappingProxyType(
    {
        ReconcileStatus.FILLED: CommandStatus.FILLED,
        ReconcileStatus.PENDING: CommandStatus.SENT,
        ReconcileStatus.NOT_EXECUTED: CommandStatus.FAILED,
    }
)


class TransitionError(Exception):
    """Transition absente du schéma, ou opération demandée dans un état qui ne la permet pas."""


class CommandJournal(Protocol):
    """État durable de chaque commande."""

    def status(self, command_id: UUID) -> CommandStatus | None: ...

    def move(self, command_id: UUID, before: CommandStatus, after: CommandStatus) -> None:
        """Écrit ``after`` durablement si l'état enregistré est encore ``before``, en une seule opération atomique ;
        lève une exception sinon. Au retour, l'écriture survit à un arrêt brutal."""
        ...


def check_transition(before: CommandStatus, after: CommandStatus) -> None:
    if after not in TRANSITIONS.get(before, frozenset()):
        raise TransitionError(f"transition interdite : {before.value} -> {after.value}")


def adds_risk(command: Command) -> bool:
    """Toute ouverture ajoute du risque ; une commande de gestion n'en ajoute jamais (stop resserré, réduction,
    fermeture, annulation)."""
    return isinstance(command, OrderCommand)


def _volume_to_execute(command: Command) -> Decimal | None:
    """Volume que la commande exécute elle-même ; ``None`` pour un ordre en attente, un stop ou une annulation."""
    if isinstance(command, OrderCommand):
        return command.volume_lots if command.order_type is OrderType.MARKET else None
    if command.action is ManagementAction.CLOSE:
        return command.position_volume_lots
    return command.close_volume_lots


def sent_status(command: Command, result: BrokerTradeResult) -> CommandStatus:
    """État après une réponse du courtier. Une réponse incomplète ou contradictoire est ``UNKNOWN``."""
    if result.outcome is not SendOutcome.EXECUTED:
        return CommandStatus.REJECTED if result.outcome is SendOutcome.REFUSED else CommandStatus.UNKNOWN
    wanted = _volume_to_execute(command)
    if wanted is None or result.known_retcode is TradeRetcode.PLACED:
        return CommandStatus.SENT  # accepté par le serveur, rien d'exécuté par la commande elle-même
    if result.price is not None and result.volume is not None:
        if result.known_retcode is TradeRetcode.DONE and result.volume == wanted:
            return CommandStatus.FILLED
        if result.known_retcode is TradeRetcode.DONE_PARTIAL and 0 < result.volume < wanted:
            return CommandStatus.PARTIALLY_FILLED
    return CommandStatus.UNKNOWN


def settled_status(found: ReconcileStatus) -> CommandStatus:
    """État d'une commande ``UNKNOWN`` après réconciliation ; ``UNKNOWN`` si rien n'est sûr. ``PARTIALLY_FILLED``
    y reste aussi : le schéma figé n'a pas cette transition, la décision appartient au propriétaire."""
    return _SETTLED.get(found, CommandStatus.UNKNOWN)


class Dispatcher:
    """``prepare`` ne transmet rien et rend un appel qui va droit à ``order_send``. ``stop_state`` rend l'arrêt
    d'urgence connu du compte, ou ``None`` en cas de doute (``KillSwitch.state``)."""

    def __init__(
        self,
        *,
        journal: CommandJournal,
        prepare: Callable[[Command], Call],
        stop_state: Callable[[str], KillSwitchState | None],
        clock: Clock,
    ) -> None:
        self._journal = journal
        self._prepare = prepare
        self._stop_state = stop_state
        self._clock = clock

    def dispatch(self, command: Command) -> CommandStatus:
        """Envoie une commande ``PENDING``, au plus une fois, et rend son nouvel état."""
        status = self._journal.status(command.command_id)
        if status is not CommandStatus.PENDING:
            raise TransitionError(f"seule une commande PENDING s'envoie (état : {status})")
        if self._expired(command):
            return self._move(command, status, CommandStatus.EXPIRED)
        if not self._may_add_risk(command):
            return self._move(command, status, CommandStatus.CANCELLED)
        try:
            call = self._prepare(command)
        except Exception as exc:  # rien n'a été transmis : refus certain, jamais silencieux
            self._warn("dispatch.preparation_failed", command, exc)
            return self._move(command, status, CommandStatus.REJECTED)
        if self._expired(command):
            return self._move(command, status, CommandStatus.EXPIRED)
        status = self._move(command, status, CommandStatus.SENDING)
        # Rien ne doit s'intercaler entre cette relecture et l'appel.
        if self._expired(command) or not self._may_add_risk(command):
            return self._move(command, status, CommandStatus.REJECTED)
        return self._move(command, status, self._call(command, call))

    def recover(self, command_id: UUID) -> CommandStatus | None:
        """Au démarrage : une commande restée en ``SENDING`` a pu partir, son issue est inconnue."""
        status = self._journal.status(command_id)
        if status is not CommandStatus.SENDING:
            return status
        self._journal.move(command_id, status, CommandStatus.UNKNOWN)
        return CommandStatus.UNKNOWN

    def settle(self, command: Command, found: ReconcileStatus) -> CommandStatus:
        """Applique une réconciliation à une commande ``UNKNOWN``. Elle cherche des exécutions : elle ne prouve rien
        d'un stop déplacé ni d'une annulation, qui restent ``UNKNOWN`` (jalon 1.7.2)."""
        status = self._journal.status(command.command_id)
        if status is not CommandStatus.UNKNOWN:
            raise TransitionError(f"seule une commande UNKNOWN se réconcilie (état : {status})")
        executes_nothing = isinstance(command, ManagementCommand) and _volume_to_execute(command) is None
        after = status if executes_nothing else settled_status(found)
        return status if after is status else self._move(command, status, after)

    def _move(self, command: Command, before: CommandStatus, after: CommandStatus) -> CommandStatus:
        check_transition(before, after)
        self._journal.move(command.command_id, before, after)
        return after

    def _expired(self, command: Command) -> bool:
        return self._clock.now() >= command.expires_at

    def _may_add_risk(self, command: Command) -> bool:
        """Vrai pour toute commande qui n'ajoute pas de risque, sans lire l'arrêt ; sinon, vrai seulement si l'absence
        d'arrêt est établie."""
        if not adds_risk(command):
            return True
        try:
            state = self._stop_state(command.account_ref)
        except Exception as exc:  # lecture impossible : doute, donc refus, jamais silencieux
            self._warn("dispatch.stop_unreadable", command, exc)
            return False
        return state is not None and state.level is KillSwitchLevel.NONE

    def _call(self, command: Command, call: Call) -> CommandStatus:
        try:
            result = call()
        except BrokerDisconnectedError as exc:  # garantie du port : constaté avant tout appel
            self._warn("dispatch.not_transmitted", command, exc)
            return CommandStatus.REJECTED
        except Exception as exc:  # la demande a pu partir
            self._warn("dispatch.outcome_unknown", command, exc)
            return CommandStatus.UNKNOWN
        return sent_status(command, result)

    @staticmethod
    def _warn(event: str, command: Command, exc: Exception) -> None:
        _log.warning(event, command_id=str(command.command_id), error=type(exc).__name__)
