"""Alerte : le carnet des sorties n'est pas encore relu, donc aucune fermeture ne part (ADR 0058, § 8).

Celles qui étaient dues avant le redémarrage sont dans ce carnet, et personne ne les connaît. La ligne nomme donc tout
ce que le compte montre ; ``decided`` dit seulement ce que ce programme a décidé de fermer. Un ordre en attente y figure
parce qu'il peut encore ouvrir une position, qui ne se fermerait pas : son annulation, elle, n'attend pas le carnet.

- ``xm_exits.none_can_leave``, critique : après 60 secondes sans carnet, puis toutes les 5 minutes, et dès qu'une
  position, un ordre ou une décision s'ajoute. Elle ne se tait que devant un compte lu vide à ce passage, sans fermeture
  décidée ;
- ``xm_exits.can_leave_again`` : le carnet est relu. Il le reste jusqu'à la fin du programme.

Aucune décision ne dépend de ce module : il ne retient ni ne presse aucune sortie.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Final

from traderia.control_service.repeated_alerts import RepeatedAlerts
from traderia.observability.logging import get_logger

_log = get_logger(__name__)

UNREAD_AFTER_SECONDS: Final = 60.0
_NONE_CAN_LEAVE: Final = "xm_exits.none_can_leave"


@dataclass(frozen=True, slots=True, kw_only=True)
class AccountSeen:
    """Ce qu'une lecture montre du compte. ``orders_whole`` faux : un ordre en attente peut manquer."""

    positions: frozenset[int]
    orders: frozenset[int]
    orders_whole: bool

    @property
    def empty(self) -> bool:
        return self.orders_whole and not self.positions and not self.orders


class UnreadBook:
    """Un compte, un seul fil : celui de sa boucle."""

    def __init__(self, account_ref: str, monotonic: Callable[[], float]) -> None:
        self._ref = account_ref
        self._monotonic = monotonic
        self._since: float | None = None
        self._repeated = RepeatedAlerts(monotonic)
        self._last_seen = AccountSeen(positions=frozenset(), orders=frozenset(), orders_whole=False)
        self._named: frozenset[tuple[str, int]] = frozenset()  # grandit : une liste qui va et vient ne se redit pas

    def read(self) -> None:
        """À chaque passage où le carnet est relu."""
        if self._repeated.over(_NONE_CAN_LEAVE):
            _log.info("xm_exits.can_leave_again", account_ref=self._ref)

    def unread(self, seen: AccountSeen | None, *, decided: Iterable[int]) -> None:
        """À chaque passage où il ne l'est pas. ``seen`` : la lecture de ce passage ; sans elle, ``None``, la dernière
        reste. ``decided`` : les positions que ce programme a décidé de fermer."""
        now = self._monotonic()
        if self._since is None:
            self._since = now
        self._last_seen = seen or self._last_seen
        waited, shown, asked = now - self._since, self._last_seen, frozenset(decided)
        if waited < UNREAD_AFTER_SECONDS or (seen is not None and seen.empty and not asked):
            return
        lists = {"position": shown.positions, "order": shown.orders, "decided": asked}
        self._named |= {(kind, ticket) for kind, tickets in lists.items() for ticket in tickets}
        if self._repeated.due(_NONE_CAN_LEAVE, self._named):
            _log.critical(
                _NONE_CAN_LEAVE,
                account_ref=self._ref,
                position_tickets=sorted(shown.positions),
                order_tickets=sorted(shown.orders),
                decided=sorted(asked),
                positions_read=seen is not None,
                waited_seconds=int(waited),
            )


__all__ = ["UNREAD_AFTER_SECONDS", "AccountSeen", "UnreadBook"]
