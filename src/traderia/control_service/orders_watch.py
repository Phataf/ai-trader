"""La liste des ordres en attente n'est pas complète : le dire au propriétaire (ADR 0058, § 5, point 9).

Pendant ce temps les fermetures partent, et les entrées sont fermées. Ce module compte et écrit : aucune décision n'en
dépend. Trois lignes :

- ``xm_reading.orders_unknown``, critique, tout de suite : un ordre que le programme ne connaît pas est à retirer à la
  main ;
- ``xm_reading.orders_unread``, critique, après 60 secondes : la liste manque, ou montre un ordre passager ;
- ``xm_reading.orders_read_again`` : la liste est complète, après l'une des deux autres.

**Un seul compteur, que seule une liste complète remet à zéro.** Une autre cause, un autre numéro ou un passage
interrompu ne le remettent pas : des causes qui alternent n'alerteraient jamais.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from typing import Final

from traderia.control_service.exit_alerts import OVERDUE_AFTER_SECONDS
from traderia.control_service.repeated_alerts import RepeatedAlerts
from traderia.observability.logging import get_logger

_log = get_logger(__name__)

UNREAD_AFTER_SECONDS: Final = OVERDUE_AFTER_SECONDS
_UNKNOWN: Final = "xm_reading.orders_unknown"
_UNREAD: Final = "xm_reading.orders_unread"


class OrdersWatch:
    """Un compte, un seul fil : celui de sa boucle."""

    def __init__(self, account_ref: str, *, monotonic: Callable[[], float]) -> None:
        self._ref = account_ref
        self._monotonic = monotonic
        self._since: float | None = None  # première lecture sans liste complète, depuis la dernière qui l'était
        self._alerts = RepeatedAlerts(monotonic)

    def whole(self) -> None:
        self._since = None
        said = [self._alerts.over(event) for event in (_UNKNOWN, _UNREAD)]
        if any(said):
            _log.info("xm_reading.orders_read_again", account_ref=self._ref)

    def missing(self, error_type: str, *, unknown: Mapping[int, str], by_hand: Collection[int]) -> None:
        """``unknown`` : chaque ordre inconnu et sa cause ; vide si la liste n'a pas été rendue. ``by_hand`` : ceux
        d'entre eux que le propriétaire doit retirer lui-même."""
        now = self._monotonic()
        if self._since is None:
            self._since = now
        waited = now - self._since
        if by_hand:
            event, tell = _UNKNOWN, self._alerts.due(_UNKNOWN, frozenset(by_hand))
        else:
            event, tell = _UNREAD, waited >= UNREAD_AFTER_SECONDS and self._alerts.due(_UNREAD)
        if tell:
            tickets = sorted(unknown)
            _log.critical(
                event,
                account_ref=self._ref,
                order_tickets=tickets,
                why=[unknown[ticket] for ticket in tickets],
                waited_seconds=int(waited),
                error_type=error_type,
            )


__all__ = ["UNREAD_AFTER_SECONDS", "OrdersWatch"]
