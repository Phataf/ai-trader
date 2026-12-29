"""Ordres d'ouverture en attente d'un compte XM : lesquels annuler, sous quel motif, et lesquels ont disparu sans que
leur sort soit prouvé (ADR 0058, § 8 et 10).

Ce module décide seulement. L'annulation se signe, part et se prouve ailleurs (``runtime.xm_cancels``).

- **Arrêt demandé** : ceux du programme. Un ordre d'un autre programme n'est jamais touché : alerte, et la fin attend,
  car il peut encore ouvrir une position.
- **Arrêt d'urgence « tout fermer »** : tous (``EmergencyCancels.acting``).
- **Sinon, aucun** : un reste n'est jamais annulé d'office (ADR 0045).
- **Un reste certain** : un ordre accepté dont tout le volume attend, ou un ordre exécuté en partie dont une partie
  attend. Tout autre état, ou un volume qui le contredit, est incertain : alerte, jamais d'annulation à l'aveugle, et la
  fin attend aussi. Ce n'est pas un échec : le gardien n'a aucune raison de fermer les positions pour cela.
- **Une alerte finit quand sa cause a été relue sans elle**, pour chaque ordre qu'elle nomme : son état est redevenu
  certain, ou son sort est prouvé. Une liste où il manque ne finit rien.
- **Un ordre disparu reste dû** tant que son sort n'est pas prouvé : il a pu s'exécuter pendant son annulation. Suivis :
  tout ordre vu pendant un arrêt ou au passage juste avant, même d'un autre programme, et tout ordre qui porte une
  annulation signée. D'ici là, les entrées sont fermées et un arrêt demandé ne finit pas.

**La décision survit au programme.** L'annulation signée en est la trace en base, écrite avant tout envoi : après un
redémarrage, un ordre qui en porte une est encore dû, même sans nouvelle demande d'arrêt, et son sort se cherche une
fois. L'arrêt d'urgence, lui, se relit à chaque passage. Une décision jamais signée se perd avec le programme, qui n'a
alors pas confirmé sa fin.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from datetime import datetime
from typing import Final

from traderia.control_service.loop import DueExit
from traderia.control_service.repeated_alerts import RepeatedAlerts
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import ManagementReason
from traderia.core.ports import BrokerOrder, Clock, OrderState
from traderia.observability.logging import get_logger

_log = get_logger(__name__)

_FOREIGN: Final = "resting_orders.foreign"
_UNCERTAIN: Final = "resting_orders.uncertain"


def certain_rest(order: BrokerOrder) -> bool:
    """L'état et les volumes disent la même chose : quelque chose attend encore, et rien d'autre n'est en cours."""
    left, whole = order.volume_current, order.volume_initial
    if order.state is OrderState.PLACED:
        return 0 < left == whole
    return order.state is OrderState.PARTIAL and 0 < left < whole


class RestingOrders:
    """Un compte, un seul fil. ``emergency`` : ``EmergencyCancels.acting``. ``signed`` : les annulations signées du
    compte, relues en base ; une erreur remonte."""

    def __init__(
        self,
        *,
        account_ref: str,
        magic: int,
        emergency: Callable[[], bool],
        signed: Callable[[], Iterable[ManagementCommand]],
        clock: Clock,
        monotonic: Callable[[], float],
    ) -> None:
        self._ref = account_ref
        self._magic = magic
        self._emergency = emergency
        self._signed = signed
        self._clock = clock
        self._alerts = RepeatedAlerts(monotonic)
        self._begun: frozenset[int] | None = None  # annulés à un arrêt demandé, avant ce démarrage ; lu une fois
        self._due: dict[int, tuple[ManagementReason, datetime]] = {}
        self._watched: dict[int, datetime] = {}  # leur sort n'est pas prouvé
        self._inherited: frozenset[int] = frozenset()  # suivis d'après la base seule, jamais vus par ce programme
        self._present: frozenset[int] = frozenset()
        self._told: dict[str, set[int]] = {}  # alertes en cours, et les ordres que chacune nomme

    @property
    def unsure(self) -> bool:
        """L'alerte « état incertain » est en cours."""
        return _UNCERTAIN in self._told

    def decide(self, orders: Sequence[BrokerOrder], *, stopping: bool) -> None:
        """``orders`` : tous ceux que ce passage a pu lire. Un ordre qui manque à une liste incomplète compte comme
        disparu : son sort se cherche, et rien ne le prouvera s'il attend encore."""
        emergency = self._emergency()
        self._assign(orders, stopping=stopping, emergency=emergency)
        if self._begun is None:  # ce qui est déjà dû l'est, même si cette lecture échoue
            signed = tuple(self._signed())
            before = {one.order_ticket: one.created_at for one in signed if one.order_ticket is not None}
            self._inherited = frozenset(before) - frozenset(self._watched) - self._present
            self._watched = before | self._watched
            self._begun = frozenset(
                one.order_ticket
                for one in signed
                if one.order_ticket is not None and one.reason is ManagementReason.PENDING_EXPIRY
            )
            self._assign(orders, stopping=stopping, emergency=emergency)

    def due(self) -> tuple[DueExit, ...]:
        """À annuler, puis disparus."""
        resting = [(ticket, since) for ticket, (_, since) in self._due.items()]
        gone = [(ticket, since) for ticket, since in self._watched.items() if ticket not in self._present]
        return tuple(DueExit(position_ticket=None, order_ticket=ticket, due_since=at) for ticket, at in resting + gone)

    def reason(self, ticket: int) -> ManagementReason | None:
        """``None`` : cet ordre n'est pas, ou plus, à annuler."""
        found = self._due.get(ticket)
        return None if found is None else found[0]

    def vanished(self) -> frozenset[int]:
        """Suivis, et absents de la dernière lecture."""
        return frozenset(self._watched) - self._present

    def over(self, ticket: int) -> bool:
        """Son sort est prouvé. ``True`` : ce programme l'a vu en attente ; sinon, il date d'un lancement d'avant."""
        self._watched.pop(ticket, None)
        for event in tuple(self._told):
            self._ended(event, {ticket})
        return ticket not in self._inherited

    def _assign(self, orders: Sequence[BrokerOrder], *, stopping: bool, emergency: bool) -> None:
        reasons = {order.ticket: self._why(order, stopping=stopping, emergency=emergency) for order in orders}
        wanted = [order for order in orders if reasons[order.ticket] is not None]
        uncertain = tuple(order.ticket for order in wanted if not certain_rest(order))
        foreign = tuple(order.ticket for order in orders if stopping and reasons[order.ticket] is None)
        now, before = self._clock.now(), self._due
        just_before, self._present = self._present, frozenset(reasons)
        if stopping or emergency:  # l'arrêt a pu arriver entre deux lectures, et l'ordre s'exécuter dans le même temps
            for ticket in just_before | self._present:
                self._watched.setdefault(ticket, now)
        self._due = {
            order.ticket: (reason, before[order.ticket][1] if order.ticket in before else now)
            for order in wanted
            if certain_rest(order) and (reason := reasons[order.ticket]) is not None
        }
        self._ended(_UNCERTAIN, {order.ticket for order in orders if certain_rest(order)})
        self._tell(_UNCERTAIN, uncertain)
        self._tell(_FOREIGN, foreign)

    def _why(self, order: BrokerOrder, *, stopping: bool, emergency: bool) -> ManagementReason | None:
        """Le motif du programme d'abord : il n'attend pas la copie de l'arrêt d'urgence."""
        if order.magic == self._magic and (stopping or order.ticket in (self._begun or ())):
            return ManagementReason.PENDING_EXPIRY
        return ManagementReason.KILL_SWITCH if emergency else None

    def _tell(self, event: str, tickets: tuple[int, ...]) -> None:
        if not tickets:
            return
        self._told.setdefault(event, set()).update(tickets)
        if self._alerts.due(event, tickets):
            _log.critical(event, account_ref=self._ref, order_tickets=list(tickets))

    def _ended(self, event: str, tickets: set[int]) -> None:
        """Relus, ou prouvés : la cause n'est plus là pour ces ordres. L'alerte finit avec le dernier qu'elle nomme."""
        told = self._told.get(event)
        if told is None:
            return
        told -= tickets
        if not told:
            del self._told[event]
            self._alerts.over(event)
            _log.warning("resting_orders.cleared", account_ref=self._ref, ended=[event])


__all__ = ["RestingOrders", "certain_rest"]
