"""Machine à états d'une commande et envoi au courtier, au plus une fois (jalons 1.7.1 et 1.7.2 ;
``docs/contracts/README.md``).

Déroulement d'une commande ``PENDING`` :

1. échéance (``EXPIRED``), puis signature, compte, serveur et mode (``verify``, ``REJECTED``) ;
2. ce qui retient la commande (``CANCELLED``) : pour une entrée, les doutes sur le gardien et les issues inconnues
   (``entry_doubts``), puis l'arrêt d'urgence ; pour un stop déplacé, un déplacement précédent à l'issue inconnue,
   puis l'intervalle minimal entre deux modifications de la position (AC1-18, ``modifications.py``) ;
3. ``prepare`` : tout ce qui prend du temps (``order_check``, attente du quota, liaison), sans rien transmettre ; rend
   l'appel prêt à partir. Pour une entrée, la liste de ce que le compte porte juste avant l'envoi se lit ensuite
   (``entry_start``). Un échec est un refus certain (``REJECTED``) ;
4. ``verify`` de nouveau, car le compte peut changer dans le terminal pendant l'attente, puis échéance ;
5. ``SENDING`` écrit durablement, avec cette liste pour une entrée, par comparaison avec l'état attendu : un seul
   processus peut l'obtenir. Pour un stop déplacé, l'intervalle est relu juste avant, sous le verrou de (compte,
   position) : de deux modifications simultanées, une seule passe (``CANCELLED`` pour l'autre) ;
6. échéance, puis point 2 relu, l'arrêt d'urgence en dernier. Rien ne s'intercale avant l'appel ; un refus reste certain
   (``REJECTED``) ;
7. l'appel. Seuls un refus listé du courtier et ``BrokerDisconnectedError`` sont certains ; tout le reste est
   ``UNKNOWN`` et ne sera jamais renvoyé.

Une commande trouvée en ``SENDING`` au redémarrage devient ``UNKNOWN`` (``recover``). Une fermeture, une réduction
ou une annulation ne lit jamais ni l'arrêt d'urgence, ni le gardien, ni les issues inconnues : elle ne doit pas en
dépendre ; elle ne lit pas non plus l'intervalle des modifications et n'en prend jamais le verrou.

Chaque changement d'état porte son motif. Une fermeture refusée ici n'est pas renvoyée : le service de contrôle lit ce
motif et décide une nouvelle commande (``traderia.control.exits``).

**À ne brancher sur aucun adaptateur réel avant le jalon 1.7.3** (journal durable, sorties reconstruites après un
redémarrage).
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from decimal import Decimal
from functools import cache
from types import MappingProxyType
from typing import Final, Protocol
from uuid import UUID

import structlog

from traderia.core.contracts import ExecutionReport, KillSwitchState, ManagementCommand, OrderCommand
from traderia.core.contracts.enums import CommandStatus, KillSwitchLevel, ManagementAction, OrderType
from traderia.core.ports import (
    BrokerDisconnectedError,
    BrokerError,
    BrokerTradeResult,
    Clock,
    SendOutcome,
    TradeRetcode,
)

from .modifications import Modifications
from .position_numbers import KnownPosition, PositionReader, only_its_ticket
from .prepare import PreparationRefusedError
from .reconcile import ReconcileResult, ReconcileStatus
from .settlement import Settlement

_log = structlog.get_logger(__name__)

type Command = OrderCommand | ManagementCommand
type Known = Callable[[], KnownPosition]
type Call = Callable[[], BrokerTradeResult]
type Refusal = tuple[CommandStatus | None, str]  # état de refus et motif ; None : la commande continue

_LATE: Final = "échéance dépassée"
_CALLING: Final = "appel au terminal"
_VOLUME_LOST: Final = "volume signé perdu, non comparé"

REFUSAL_CODE: Final = re.compile(r"[A-Z][A-Z_]{2,39}")
"""Forme d'un code de refus fixe : ni chiffre, ni espace, donc jamais une valeur lue."""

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
        CommandStatus.UNKNOWN: frozenset(
            {CommandStatus.FILLED, CommandStatus.SENT, CommandStatus.FAILED, CommandStatus.PARTIALLY_FILLED}
        ),
    }
)
"""Transitions du schéma figé ; tout état absent de la table est définitif. ``UNKNOWN -> PARTIALLY_FILLED`` : par la
réconciliation seulement, sur un résultat ``final`` (ADR 0045)."""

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

    def move(self, command_id: UUID, before: CommandStatus, after: CommandStatus, reason: str) -> None:
        """Écrit durablement ``after`` et son motif si l'état enregistré est encore ``before``, en une seule
        opération atomique ; lève une exception sinon. Au retour, l'écriture survit à un arrêt brutal."""
        ...


@dataclass(frozen=True, slots=True, kw_only=True)
class EntryOutcome:
    """Issue d'une entrée à écrire. ``report`` porte son numéro d'ordre ; ``None`` : il n'y en a aucun à garder."""

    status: CommandStatus
    reason: str
    report: ExecutionReport | None = None


class EntryOutcomes(Protocol):
    """Issue d'une entrée et numéro d'ordre du courtier, écrits ensemble (``outcome_reports.OutcomeReports``)."""

    def sent(
        self, command: OrderCommand, status: CommandStatus, reason: str, result: BrokerTradeResult
    ) -> EntryOutcome: ...

    def found(self, command: OrderCommand, seen: ReconcileStatus | ReconcileResult) -> EntryOutcome: ...

    def write(
        self, command: OrderCommand, before: CommandStatus, outcome: EntryOutcome, report: ExecutionReport
    ) -> None: ...


class EntryStarts(Protocol):
    """Ce que le compte porte juste avant l'envoi d'une entrée, écrit avec ``SENDING`` (``entry_start.EntryStart``)."""

    def numbers(self) -> frozenset[int]: ...

    def write(self, command: OrderCommand, reason: str, numbers: frozenset[int]) -> None: ...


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


def settled_status(found: ReconcileStatus | ReconcileResult) -> CommandStatus:
    """État d'une commande ``UNKNOWN`` après réconciliation ; ``UNKNOWN`` si rien n'est sûr (ADR 0045).

    Une exécution partielle n'est réglée que sur un résultat ``final`` : reliquat clos chez le courtier. Un reliquat
    encore ouvert laisse la commande ``UNKNOWN``, donc bloquante, jusqu'à sa clôture ; rien n'est renvoyé. Un statut
    seul ne dit pas si le reliquat est clos : il n'est jamais pris pour final. Le registre des issues inconnues suit
    la même règle (``reconcile.settles``)."""
    if isinstance(found, ReconcileResult):
        if found.status is ReconcileStatus.PARTIALLY_FILLED:
            return CommandStatus.PARTIALLY_FILLED if found.final else CommandStatus.UNKNOWN
        found = found.status
    return _SETTLED.get(found, CommandStatus.UNKNOWN)


class Dispatcher:
    """``verify`` et ``entry_doubts`` rendent des motifs de refus, vides si tout est conforme. ``prepare`` ne transmet
    rien et rend un appel qui va droit à ``order_send``. ``stop_move_unknown`` dit si un déplacement de stop précédent
    de la position est à l'issue inconnue. ``stop_state`` rend l'arrêt d'urgence connu du compte, ou ``None`` en cas de
    doute (``KillSwitch.state``). Toute exception de ces lectures vaut un refus. ``exit_reads`` ouvre, autour de toute
    l'expédition d'une commande, le bloc où ses lectures prennent la réserve des sorties si elle en est une
    (``Mt5Broker.exit_reads``, D4) ; par défaut, un bloc sans effet. ``sending_note`` complète le motif du passage à
    ``SENDING``, écrit après la dernière vérification : une composition simulée y inscrit la clé qui a vérifié la
    signature, car elle disparaît avec le processus. Sans elle, le motif ne change pas. ``outcomes`` écrit l'issue d'une
    entrée avec son numéro d'ordre (``outcome_reports``) ; jamais appelé pour une sortie. Sans lui, l'issue s'écrit
    seule.
    ``position`` rend tous les numéros de la position dont on déplace le stop (``position_numbers``), lus une seule fois
    par expédition ; jamais appelé pour une autre commande."""

    def __init__(
        self,
        *,
        journal: CommandJournal,
        verify: Callable[[Command], tuple[str, ...]],
        prepare: Callable[[Command], Call],
        entry_doubts: Callable[[str], tuple[str, ...]],
        stop_move_unknown: Callable[[int], bool],
        stop_state: Callable[[str], KillSwitchState | None],
        clock: Clock,
        modifications: Modifications,
        exit_reads: Callable[[Command], AbstractContextManager[None]] = lambda command: nullcontext(),
        sending_note: Callable[[Command], str] | None = None,
        outcomes: EntryOutcomes | None = None,
        starts: EntryStarts | None = None,
        position: PositionReader = only_its_ticket,
    ) -> None:
        self._journal = journal
        self._verify = verify
        self._prepare = prepare
        self._entry_doubts = entry_doubts
        self._stop_move_unknown = stop_move_unknown
        self._stop_state = stop_state
        self._clock = clock
        self._modifications = modifications
        self._exit_reads = exit_reads
        self._sending_note = sending_note
        self._outcomes = outcomes
        self._starts = starts
        self._position = position

    def dispatch(self, command: Command) -> CommandStatus:
        """Envoie une commande ``PENDING``, au plus une fois, et rend son nouvel état."""
        with self._exit_reads(command):
            return self._dispatch(command)

    def _dispatch(self, command: Command) -> CommandStatus:
        status = self._journal.status(command.command_id)
        if status is not CommandStatus.PENDING:
            raise TransitionError(f"seule une commande PENDING s'envoie (état : {status})")
        known = cache(lambda: self._known(command))  # une exception ne se garde pas : la suite est un refus
        refused, reason = self._before_preparing(command, known)
        if refused is not None:
            return self._move(command, status, refused, reason)
        try:
            call = self._prepare(command)
            numbers = self._numbers_before(command)
        except Exception as exc:  # rien n'a été transmis : refus certain, jamais silencieux
            self._warn("dispatch.preparation_failed", command, exc)
            why = f"préparation impossible : {_describe(exc)}{_coded(exc)}"
            return self._move(command, status, CommandStatus.REJECTED, why)
        refused, reason = self._after_preparing(command)
        if refused is not None:
            return self._move(command, status, refused, reason)
        note = "" if self._sending_note is None else self._sending_note(command)
        sending = f"{_CALLING} ; {note}" if note else _CALLING
        with self._position_lock(command, known):  # aucun verrou pour une sortie
            too_soon = self._too_soon(command, known)
            if too_soon:
                return self._move(command, status, CommandStatus.CANCELLED, too_soon)
            status = self._start(command, status, sending, numbers)
        # Rien ne doit s'intercaler entre cette relecture et l'appel.
        hindrance = _LATE if self._expired(command) else self._hindrance(command, known)
        if hindrance:
            return self._move(command, status, CommandStatus.REJECTED, hindrance)
        return self._send(command, status, call)

    def _send(self, command: Command, status: CommandStatus, call: Call) -> CommandStatus:
        after, reason, result = self._call(command, call)
        if result is not None and self._outcomes is not None and isinstance(command, OrderCommand):
            return self._conclude(command, status, self._outcomes.sent(command, after, reason, result))
        return self._move(command, status, after, reason)

    def recover(self, command_id: UUID) -> CommandStatus | None:
        """Au démarrage : une commande restée en ``SENDING`` a pu partir, son issue est inconnue."""
        status = self._journal.status(command_id)
        if status is not CommandStatus.SENDING:
            return status
        self._journal.move(command_id, status, CommandStatus.UNKNOWN, "processus interrompu pendant l'envoi")
        return CommandStatus.UNKNOWN

    def settle(self, command: Command, found: ReconcileStatus | ReconcileResult) -> CommandStatus:
        """Applique une réconciliation à une commande ``UNKNOWN``. Elle cherche des exécutions : elle ne prouve rien
        d'un stop déplacé ni d'une annulation, qui restent ``UNKNOWN`` (voir ``apply``). Le résultat complet dit si une
        exécution partielle est définitive (``settled_status``)."""
        status = self._unknown(command)
        if self._outcomes is not None and isinstance(command, OrderCommand):
            outcome = self._outcomes.found(command, found)
            return status if outcome.status is status else self._conclude(command, status, outcome)
        executes_nothing = isinstance(command, ManagementCommand) and _volume_to_execute(command) is None
        after = status if executes_nothing else settled_status(found)
        seen = found.status if isinstance(found, ReconcileResult) else found
        if after is status:
            return status
        return self._move(command, status, after, f"réconciliation : {seen.value}")

    def settle_without_text(self, command_id: UUID, found: ReconcileResult, signed_volume_lost: bool) -> CommandStatus:
        """``settle`` pour une **fermeture** dont le texte signé ne se lit plus : son numéro suffit, et rien d'autre de
        la commande ne sert à écrire. ``signed_volume_lost`` : le volume signé n'a pas pu être comparé, et l'issue
        écrite le dit (ADR 0045, amendement 1)."""
        status = self._without_outcome(command_id)
        after = settled_status(found)
        if after is status:
            return status
        check_transition(status, after)
        note = f" ; {_VOLUME_LOST}" if signed_volume_lost else ""
        self._journal.move(command_id, status, after, f"réconciliation : {found.status.value}{note}")
        return after

    def apply(self, command: Command, settlement: Settlement) -> CommandStatus:
        """Applique à une commande ``UNKNOWN`` la lecture qui suit un stop déplacé ou une annulation."""
        status = self._unknown(command)
        if settlement.status is status:
            return status  # rien de prouvé, même si l'entrée au registre a cessé de bloquer
        return self._move(command, status, settlement.status, settlement.reason)

    def _unknown(self, command: Command) -> CommandStatus:
        return self._without_outcome(command.command_id)

    def _without_outcome(self, command_id: UUID) -> CommandStatus:
        status = self._journal.status(command_id)
        if status is not CommandStatus.UNKNOWN:
            raise TransitionError(f"seule une commande UNKNOWN se réconcilie (état : {status})")
        return status

    def _move(self, command: Command, before: CommandStatus, after: CommandStatus, reason: str) -> CommandStatus:
        check_transition(before, after)
        self._journal.move(command.command_id, before, after, reason)
        return after

    def _numbers_before(self, command: Command) -> frozenset[int] | None:
        """``None`` : rien à écrire. Une sortie ne lit jamais cette liste."""
        return self._starts.numbers() if self._starts is not None and isinstance(command, OrderCommand) else None

    def _start(
        self, command: Command, before: CommandStatus, reason: str, numbers: frozenset[int] | None
    ) -> CommandStatus:
        after = CommandStatus.SENDING
        if self._starts is None or numbers is None or not isinstance(command, OrderCommand):
            return self._move(command, before, after, reason)
        check_transition(before, after)
        self._starts.write(command, reason, numbers)
        return after

    def _conclude(self, command: OrderCommand, before: CommandStatus, outcome: EntryOutcome) -> CommandStatus:
        """Écrit l'issue d'une entrée, avec son numéro d'ordre s'il y en a un : les deux, ou aucun."""
        if outcome.report is None or self._outcomes is None:
            return self._move(command, before, outcome.status, outcome.reason)
        check_transition(before, outcome.status)
        self._outcomes.write(command, before, outcome, outcome.report)
        return outcome.status

    # --- refus avant l'envoi

    def _before_preparing(self, command: Command, known: Known) -> Refusal:
        if self._expired(command):
            return CommandStatus.EXPIRED, _LATE
        mismatch = self._mismatch(command)
        if mismatch:
            return CommandStatus.REJECTED, mismatch
        hindrance = self._hindrance(command, known)
        return (CommandStatus.CANCELLED, hindrance) if hindrance else (None, "")

    def _after_preparing(self, command: Command) -> Refusal:
        mismatch = self._mismatch(command)
        if mismatch:
            return CommandStatus.REJECTED, mismatch
        return (CommandStatus.EXPIRED, _LATE) if self._expired(command) else (None, "")

    def _expired(self, command: Command) -> bool:
        return self._clock.now() >= command.expires_at

    def _mismatch(self, command: Command) -> str:
        """Écart de signature, de compte, de serveur ou de mode ; vide si la commande est conforme."""
        try:
            return ", ".join(self._verify(command))
        except Exception as exc:  # vérification impossible : refus, jamais silencieux
            self._warn("dispatch.verification_failed", command, exc)
            return f"vérification impossible : {_describe(exc)}"

    def _hindrance(self, command: Command, known: Known) -> str:
        """Ce qui retient une commande conforme ; toujours vide pour une fermeture, une réduction ou une annulation,
        sans aucune lecture."""
        try:
            if adds_risk(command):
                return ", ".join(self._entry_doubts(command.account_ref)) or self._stop(command)
            return self._previous_stop_move(command, known) or self._too_soon(command, known)
        except Exception as exc:  # lecture impossible : doute, donc refus, jamais silencieux
            self._warn("dispatch.doubt_unreadable", command, exc)
            return f"contrôle illisible : {_describe(exc)}"

    def _stop(self, command: Command) -> str:
        state = self._stop_state(command.account_ref)
        if state is None:
            return "arrêt d'urgence inconnu"
        return "" if state.level is KillSwitchLevel.NONE else f"arrêt d'urgence : {state.level.value}"

    def _known(self, command: Command) -> KnownPosition:
        if not isinstance(command, ManagementCommand) or command.position_ticket is None:
            raise ValueError("position du stop à déplacer inconnue")
        return self._position(command.account_ref, command.position_ticket)

    def _previous_stop_move(self, command: Command, known: Known) -> str:
        if not isinstance(command, ManagementCommand) or command.action is not ManagementAction.MOVE_STOP:
            return ""
        position = known()
        if position.doubt:
            return position.doubt
        if any(self._stop_move_unknown(number) for number in sorted(position.numbers)):
            return "déplacement de stop précédent à l'issue inconnue"
        return ""

    def _too_soon(self, command: Command, known: Known) -> str:
        """AC1-18 : vide pour toute commande qui n'est pas un déplacement de stop, sans aucune lecture."""
        if not isinstance(command, ManagementCommand) or command.action is not ManagementAction.MOVE_STOP:
            return ""
        return self._modifications.too_soon(command, self._clock.now(), known().numbers)

    def _position_lock(self, command: Command, known: Known) -> AbstractContextManager[object]:
        if isinstance(command, ManagementCommand) and command.action is ManagementAction.MOVE_STOP:
            return self._modifications.lock(command.account_ref, known().identifier)
        return nullcontext()

    # --- appel

    def _call(self, command: Command, call: Call) -> tuple[CommandStatus, str, BrokerTradeResult | None]:
        try:
            result = call()
        except BrokerDisconnectedError as exc:  # garantie du port : constaté avant tout appel
            self._warn("dispatch.not_transmitted", command, exc)
            return CommandStatus.REJECTED, _describe(exc), None
        except Exception as exc:  # la demande a pu partir
            self._warn("dispatch.outcome_unknown", command, exc)
            return CommandStatus.UNKNOWN, _describe(exc), None
        return sent_status(command, result), f"code du courtier {result.retcode}", result

    @staticmethod
    def _warn(event: str, command: Command, exc: Exception) -> None:
        code = _refusal_code(exc)
        known = {} if code is None else {"code": code}
        _log.warning(event, command_id=str(command.command_id), error=type(exc).__name__, **known)


def _describe(exc: Exception) -> str:
    """Les messages du port courtier ne contiennent aucun secret ; ceux d'une autre exception ne sont pas repris."""
    return str(exc) if isinstance(exc, BrokerError) else type(exc).__name__


def _refusal_code(exc: Exception) -> str | None:
    """Code fixe d'une préparation refusée ; ``None`` pour toute autre exception ou un code hors de la forme admise. Le
    texte qui suit le code n'est jamais repris."""
    if isinstance(exc, PreparationRefusedError) and REFUSAL_CODE.fullmatch(exc.code):
        return exc.code
    return None


def _coded(exc: Exception) -> str:
    code = _refusal_code(exc)
    return "" if code is None else f" {code}"
