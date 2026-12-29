"""Annuler les ordres d'ouverture en attente d'un compte XM : signer, envoyer, prouver ce qu'ils sont devenus (ADR 0058,
§ 8 et 10 ; ADR 0052).

``control_service.resting_orders`` dit lesquels, et sous quel motif. Ici, aucun seuil : ``next_step`` dit s'il faut une
nouvelle commande, l'émetteur des sorties signe, et ``order_fate`` lit le sort d'un ordre disparu. Même règle qu'une
fermeture, l'ordre à la place de la position.

- **Une lecture des ordres** à chaque appel, juste avant la signature. L'ordre a disparu : rien à signer. Son reste
  n'est plus certain : rien n'est signé, il attend.
- **Les annulations déjà signées** pour cet ordre se relisent en base. Celle qui peut encore agir, ou dont l'issue est
  inconnue, n'est jamais doublée. Un échec certain demande une nouvelle commande, de plus en plus espacée, de 1 à 60
  secondes.
- **Un ordre disparu** a pu s'exécuter pendant son annulation. Son sort se prouve par l'historique des ordres et des
  transactions, et par les positions de ce passage. La même lecture règle une annulation sans réponse. Elle est commune
  à tous les ordres disparus, et s'espace, même en échec (``ProofSchedule``) : le quota d'historique n'a pas de réserve
  pour les fermetures. D'ici là, l'ordre reste dû.
- **Exécuté, en tout ou en partie** : la ligne critique ``order_filled`` nomme sa position. Elle se ferme ensuite par
  les règles ordinaires, jamais d'ici. Une position fermée depuis, d'un ordre qu'un lancement d'avant a annulé, se dit
  sans alerte : elle reviendrait à chaque démarrage.
- **Les fermetures d'abord** : elles passent avant dans ``XmExits.due``. Une annulation qui échoue ou qui attend ne
  retient aucune fermeture, et une lecture qui manque ne dit pas les sorties « non examinées » : un ordre ne protège
  aucune position.
- **L'annulation signée est la trace de la décision** (ADR 0054, amendement 1) : elle s'écrit en base avant tout envoi.
- **Le bail se prouve comme pour une fermeture** (``LeaseInHand``) : avant la première lecture du terminal, puis juste
  avant de signer. L'envoi le demande encore. Sans preuve, rien ne se lit ni ne se signe, et l'ordre reste dû.
- **Une alerte qui dure** se dit tout de suite, puis toutes les cinq minutes (``RepeatedAlerts``).
- **Aucun envoi n'est fait ici** : ``send`` est ``XmSend.close``. Dans cette phase, il ne connaît que le courtier
  factice.

Une erreur connue de la base, ou qui interrompt la boucle, remonte à ``XmExits``.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from datetime import datetime
from functools import partial
from typing import Final, Protocol
from uuid import UUID

from pydantic import ValidationError

from traderia.control.exit_issuance import ExitRefusedError, ExitRequest
from traderia.control.exits import CommandReading, ExitDuty, ExitStep, IssuedExit, PositionsReading, next_step
from traderia.control.proof_schedule import ProofSchedule
from traderia.control_service.exit_alerts import WaitCause
from traderia.control_service.loop import DueExit
from traderia.control_service.repeated_alerts import RepeatedAlerts
from traderia.control_service.resting_orders import RestingOrders, certain_rest
from traderia.control_service.xm_loop import ExitAct
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus, ManagementAction, ManagementReason
from traderia.core.ports import BrokerDeal, BrokerOrder, BrokerPosition, Clock
from traderia.core.signing import SignatureError
from traderia.mt5.errors import UnknownOrdersError
from traderia.mt5.order_fate import OrderEnd, OrderFate, order_fate, whole_history
from traderia.mt5.quota_patience import QuotaBusyError, ReadsMade
from traderia.mt5.settlement import Settlement, settle_cancellation
from traderia.observability.logging import get_logger

from .broker import _READ_ERRORS
from .exit_sending import _NEVER_LEFT, ExitIssuing
from .opening_wait import OpeningWait
from .xm_failures import XmFailures

_log = get_logger(__name__)

_ADVICE: Final = "xm_cancels.advice_alert"
_FATE_UNPROVEN: Final = "xm_cancels.fate_unproven"
_FILLED: Final = "xm_cancels.order_filled"
_HISTORY_UNREAD: Final = "xm_cancels.history_unread"
_LEASE_UNPROVEN: Final = "LEASE_UNPROVEN"  # la cause, dans les lignes de ce qui n'a pas pu se faire
_NO_ROOM: Final = "xm_cancels.no_room"
_NO_STOP: Final = "xm_cancels.waits_for_the_stop"
_NOT_SIGNED: Final = "xm_cancels.not_signed"
_ORDERS_UNREAD: Final = "xm_cancels.orders_unread"
_SIGNING_FAILED: Final = "xm_cancels.signing_failed"
_UNCERTAIN: Final = "xm_cancels.uncertain"
_SAME_FACT: Final = {_UNCERTAIN: "resting_orders.uncertain"}  # deux lignes, un seul incident pour le propriétaire

_WHY: Final[Mapping[ManagementReason, str]] = {
    ManagementReason.PENDING_EXPIRY: "annulé à l'arrêt demandé",
    ManagementReason.KILL_SWITCH: "annulé sous l'arrêt d'urgence",
}
"""``PENDING_EXPIRY`` est un usage étendu (ADR 0054, amendement 1) : jamais dit « expiré »."""


class OrdersReader(Protocol):
    def open_orders(self) -> tuple[BrokerOrder, ...]: ...

    def history_orders(self, start: int, end: int) -> tuple[BrokerOrder, ...]: ...

    def history_deals(self, start: int, end: int) -> tuple[BrokerDeal, ...]: ...


class XmCancels:
    """``positions`` : ``XmExits.positions``, celles de ce passage. ``signed`` : ``ContractStore.cancellations`` de ce
    compte. ``under_the_stop`` : l'émetteur qui cite l'arrêt d'urgence (``EmergencyCancels.citable``), ``None`` si sa
    copie n'est pas confirmée. ``apply`` écrit une issue prouvée (``Dispatcher.apply``). ``opening`` : le même que celui
    des sorties (``ExitParts``). ``room`` : ``SendQuota.room`` ; sans place, rien ne se signe. ``lease_ready`` :
    ``LeaseInHand.ready``, le même que celui des fermetures. ``brief`` : ``QuotaPatience.brief``."""

    def __init__(
        self,
        orders: RestingOrders,
        *,
        account_ref: str,
        broker: OrdersReader,
        positions: Callable[[], Sequence[BrokerPosition]],
        signed: Callable[[], Iterable[ManagementCommand]],
        read: Callable[[UUID], CommandReading | None],
        issuer: ExitIssuing,
        under_the_stop: Callable[[], ExitIssuing | None],
        send: Callable[[ManagementCommand], CommandStatus | WaitCause | None],
        apply: Callable[[ManagementCommand, Settlement], CommandStatus],
        clock: Clock,
        schedule: ProofSchedule,
        opening: OpeningWait,
        room: Callable[[], bool],
        lease_ready: Callable[[], bool],
        brief: Callable[[], AbstractContextManager[None]],
        failures: XmFailures,
        monotonic: Callable[[], float],
    ) -> None:
        self._orders = orders
        self._ref = account_ref
        self._broker = broker
        self._positions = positions
        self._signed = signed
        self._read = read
        self._issuer = issuer
        self._under_the_stop = under_the_stop
        self._send = send
        self._apply = apply
        self._clock = clock
        self._schedule = schedule
        self._opening = opening
        self._room = room
        self._lease_ready = lease_ready
        self._brief = brief
        self._failures = failures
        self._alerts = RepeatedAlerts(monotonic)
        self._told: dict[str, set[int | None]] = {}  # alertes en cours, et les ordres que chacune nomme
        self._last: dict[int, ExitAct] = {}  # réponse au dernier essai de chaque ordre encore dû

    def decide(self, orders: Sequence[BrokerOrder], *, stopping: bool) -> bool:
        """Un ordre incertain ou d'un autre programme est un doute dit, pas un échec."""
        self._orders.decide(orders, stopping=stopping)
        return True

    def due(self) -> tuple[DueExit, ...]:
        return self._orders.due()

    # --- une annulation

    def act(self, due: DueExit) -> ExitAct:
        ticket = due.order_ticket
        if ticket is None:  # une position relève de ``SignedExitSender``
            return ExitAct.BLOCKED
        if ticket in self._orders.vanished():
            self._last.pop(ticket, None)
            self._prove(self._orders.vanished())
            return ExitAct.WAITS if ticket in self._orders.vanished() else ExitAct.TRIED
        reason = self._orders.reason(ticket)
        if reason is None:  # son sort s'est prouvé plus tôt dans ce passage
            return ExitAct.TRIED
        started = self._clock.now()
        orders = self._still_waits(ticket)
        if orders is None:
            return ExitAct.WAITS
        waiting = self._waiting(ticket, reason, started)
        if waiting is None and not self._room():
            self._tell(_NO_ROOM, ticket)
            return ExitAct.WAITS
        if waiting is None:
            waiting = self._last[ticket] = self._leave(due, reason, orders, started)
        return waiting

    def _still_waits(self, ticket: int) -> Sequence[BrokerOrder] | None:
        """Les ordres relus. ``None`` : rien ne se signe à ce passage. Une lecture qui manque, bail non prouvé compris,
        ne rend pas les sorties « non examinées »."""
        if not self._lease_ready():
            self._tell(_ORDERS_UNREAD, ticket, _LEASE_UNPROVEN)
            return None
        orders: Sequence[BrokerOrder] = ()
        try:
            with self._brief():
                orders = self._broker.open_orders()
        except QuotaBusyError:
            return None
        except _READ_ERRORS as error:
            if self._failures.interruption(error) is not None:
                raise
            self._tell(_ORDERS_UNREAD, ticket, type(error).__name__)
            if isinstance(error, UnknownOrdersError):
                orders = error.readable
        order = next((one for one in orders if one.ticket == ticket), None)
        if order is None:  # disparu, ou illisible : la prochaine lecture du compte le dira
            return None
        if not certain_rest(order):
            self._tell(_UNCERTAIN, ticket)
            return None
        return orders

    def _waiting(self, ticket: int, reason: ManagementReason, at: datetime) -> ExitAct | None:
        """``None`` : une nouvelle commande est due."""
        commands = [one for one in self._signed() if one.order_ticket == ticket]
        seen = {one.command_id: self._read(one.command_id) for one in commands}
        duty = ExitDuty(
            account_ref=self._ref,
            position_ticket=ticket,
            reason=reason,
            commands=tuple(IssuedExit(command_id=one.command_id, expires_at=one.expires_at) for one in commands),
        )
        reading = PositionsReading(at=at, tickets=frozenset({ticket}))
        advice = next_step(duty, positions=reading, read=seen.get, now=self._clock.now())
        if advice.alert:
            self._tell(_ADVICE, ticket, advice.step.value)
        if advice.step is ExitStep.ISSUE:
            return None
        last = seen[commands[-1].command_id]  # sans commande, la première aurait été due
        if last is None or last.status in _NEVER_LEFT:  # le prochain essai attend son heure
            return self._last.get(ticket, ExitAct.BLOCKED)
        return ExitAct.WAITS  # la précédente peut encore agir

    def _leave(
        self, due: DueExit, reason: ManagementReason, orders: Sequence[BrokerOrder], started: datetime
    ) -> ExitAct:
        ticket = due.order_ticket
        issuer = self._issuer if reason is ManagementReason.PENDING_EXPIRY else self._under_the_stop()
        if issuer is None:
            self._tell(_NO_STOP, ticket)
            return ExitAct.BLOCKED
        request = ExitRequest(
            account_ref=self._ref, reason=reason, action=ManagementAction.CANCEL_PENDING, order_ticket=ticket
        )
        command = self._command(request, issuer, orders, started)
        if command is None:
            return ExitAct.BLOCKED
        status = self._send(command)
        if status is CommandStatus.SENT:
            self._cancelled(command)
        if status is WaitCause.MARKET_CLOSED:
            self._opening.refused(due)
            return ExitAct.WAITS
        if status is None or isinstance(status, WaitCause):  # le courtier n'a rien répondu
            return ExitAct.WAITS if status is WaitCause.QUOTA_BUSY else ExitAct.BLOCKED
        return ExitAct.TRIED

    def _command(
        self, request: ExitRequest, issuer: ExitIssuing, orders: Sequence[BrokerOrder], started: datetime
    ) -> ManagementCommand | None:
        """``None`` : rien n'est signé, et la cause est dite."""
        ticket = request.order_ticket
        if not self._lease_ready():  # relire les ordres et les annulations signées a pu durer
            self._tell(_NOT_SIGNED, ticket, _LEASE_UNPROVEN)
            return None
        try:
            return issuer.issue(
                request, positions=(), orders=orders, spec=None, positions_as_of=started, now=self._clock.now()
            )
        except ExitRefusedError as refused:
            self._tell(_NOT_SIGNED, ticket, refused.code.value)
        except (SignatureError, ValidationError) as error:
            self._tell(_SIGNING_FAILED, ticket, type(error).__name__)
        return None

    # --- un ordre disparu

    def _prove(self, gone: frozenset[int]) -> None:
        """Une lecture qui manque laisse le doute : entrées fermées, fin d'un arrêt retenue, et rien d'autre."""
        if not self._schedule.due(gone):
            return
        if not self._lease_ready():  # rien n'a été lu : reste dû au passage suivant
            self._unread(sorted(gone), _LEASE_UNPROVEN)
            return
        reads, period = ReadsMade(), whole_history(self._clock.now())
        try:
            with self._brief():
                history = reads(partial(self._broker.history_orders, *period))
                deals = reads(partial(self._broker.history_deals, *period))
        except QuotaBusyError:  # reste dû au passage suivant, sauf si une lecture a déjà pris sa place
            if reads.some:
                self._schedule.failed(gone)
            return
        except _READ_ERRORS as error:
            if self._failures.interruption(error) is not None:
                raise
            self._schedule.failed(gone)
            self._unread(sorted(gone), type(error).__name__)
            return
        self._schedule.failed(gone)  # tout est prouvé : la question aura changé
        self._settle(gone, history)
        positions = self._positions()
        for ticket in sorted(gone):
            self._found(ticket, order_fate(ticket, history=history, deals=deals, positions=positions))

    def _settle(self, gone: frozenset[int], history: Sequence[BrokerOrder]) -> None:
        """Écrit d'abord l'issue des annulations sans réponse : la base en échec, l'ordre reste dû."""
        for command in self._signed():
            if command.order_ticket not in gone:
                continue
            seen = self._read(command.command_id)
            if seen is None or seen.status is not CommandStatus.UNKNOWN:
                continue
            if self._apply(command, settle_cancellation(command, (), history)) is CommandStatus.SENT:
                self._cancelled(command)

    def _found(self, ticket: int, fate: OrderFate | None) -> None:
        if fate is None:
            self._tell(_FATE_UNPROVEN, ticket)
            return
        seen_here = self._orders.over(ticket)
        self._tell_ends(ticket)
        if fate.end is OrderEnd.NOTHING_OPENED:
            _log.info("xm_cancels.order_over", account_ref=self._ref, order_ticket=ticket)
            return
        told = {"end": fate.end.value, "position_identifiers": sorted(fate.positions)}
        if fate.end is OrderEnd.POSITION_SEEN or seen_here:
            _log.critical(_FILLED, account_ref=self._ref, order_ticket=ticket, **told)
        else:
            _log.info("xm_cancels.order_filled_before", account_ref=self._ref, order_ticket=ticket, **told)

    # --- dire

    def _tell(self, event: str, ticket: int | None, what: str | None = None) -> None:
        if self._alerts.due(f"{event}:{ticket}", what):
            self._told.setdefault(event, set()).add(ticket)
            _log.critical(event, account_ref=self._ref, order_ticket=ticket, what=what)

    def _unread(self, tickets: list[int], what: str) -> None:
        """Tous les ordres sans sort, nommés : l'alerte ne finit pas au premier prouvé, et reparle s'ils changent."""
        if self._alerts.due(_HISTORY_UNREAD, (what, *tickets)):
            self._told.setdefault(_HISTORY_UNREAD, set()).update(tickets)
            _log.critical(_HISTORY_UNREAD, account_ref=self._ref, order_tickets=tickets, what=what)

    def _tell_ends(self, proven: int) -> None:
        """Le sort de cet ordre est prouvé : il n'attend plus rien. Chaque alerte finit, sur sa propre ligne, avec le
        dernier ordre qu'elle nomme. Un passage sans elle, ou une lecture qui manque, ne finit rien."""
        for event, tickets in tuple(self._told.items()):
            tickets.discard(proven)
            if tickets:
                continue
            del self._told[event]
            if event != _UNCERTAIN or not self._orders.unsure:  # sinon ``RestingOrders`` dit encore ce fait
                _log.warning("xm_cancels.cleared", account_ref=self._ref, ended=[_SAME_FACT.get(event, event)])

    def _cancelled(self, command: ManagementCommand) -> None:
        _log.warning(
            "xm_cancels.cancelled",
            account_ref=self._ref,
            command_id=str(command.command_id),
            order_ticket=command.order_ticket,
            why=_WHY.get(command.reason, command.reason.value),
        )


__all__ = ["OrdersReader", "XmCancels"]
