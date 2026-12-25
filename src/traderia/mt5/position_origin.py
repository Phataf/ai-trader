"""Lire d'où viennent les positions ouvertes (ADR 0048, amendement 2, partie A, point 3).

La règle est dans ``traderia.control.position_origin``. Ici, les seules lectures qu'elle demande au courtier : l'ordre
d'ouverture d'une position qu'aucun numéro rendu ne nomme, et les transactions de cet ordre. L'identifiant de la
position est le numéro de cet ordre, cherché dans l'historique autour de l'ouverture de la position. Si l'un des deux
est introuvable, la position reste inconnue. Une erreur de lecture remonte : elle ne vaut jamais « inconnue » ni
« connue ».
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final, Protocol

from traderia.control.position_origin import SeenPosition, SignedEntry, seen_position, unnamed
from traderia.core.ports import BrokerDeal, BrokerOrder, BrokerPosition

HISTORY_MARGIN_SECONDS: Final = 60  # autour de l'ouverture d'une position ; heure du serveur

type _Opening = tuple[BrokerOrder | None, tuple[BrokerDeal, ...]]
_NOT_FOUND: Final[_Opening] = (None, ())


class OrderHistory(Protocol):
    def history_orders(self, start: int, end: int) -> tuple[BrokerOrder, ...]: ...

    def history_deals(self, start: int, end: int) -> tuple[BrokerDeal, ...]: ...


def seen_positions(
    broker: OrderHistory, positions: Sequence[BrokerPosition], entries: Sequence[SignedEntry]
) -> tuple[SeenPosition, ...]:
    """Ces positions, chacune avec son ordre d'ouverture et les transactions de cet ordre s'il a fallu les relire.
    L'historique ne se lit que pour une position qu'aucune entrée ne nomme."""
    openings = _openings(broker, unnamed(positions, entries))
    return tuple(seen_position(position, *openings.get(position.identifier, _NOT_FOUND)) for position in positions)


def _openings(broker: OrderHistory, positions: Sequence[BrokerPosition]) -> dict[int, _Opening]:
    if not positions:
        return {}
    opened = [position.open_time_msc // 1000 for position in positions]
    start, end = min(opened) - HISTORY_MARGIN_SECONDS, max(opened) + HISTORY_MARGIN_SECONDS
    wanted = {position.identifier for position in positions}
    orders = [order for order in broker.history_orders(start, end) if order.ticket in wanted]
    if not orders:
        return {}
    deals = broker.history_deals(start, end)
    return {order.ticket: (order, tuple(d for d in deals if d.order_ticket == order.ticket)) for order in orders}


__all__ = ["HISTORY_MARGIN_SECONDS", "OrderHistory", "seen_positions"]
