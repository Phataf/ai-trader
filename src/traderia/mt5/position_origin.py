"""Lire d'où viennent les positions ouvertes (ADR 0048, amendement 2, partie A, point 3).

La règle est dans ``traderia.control.position_origin``. Ici, la seule lecture qu'elle demande au courtier : l'ordre
d'ouverture d'une position qu'aucun numéro rendu ne nomme. Son identifiant est le numéro de cet ordre, cherché dans
l'historique autour de l'ouverture de la position. Introuvable, la position reste inconnue. Une erreur de lecture
remonte : elle ne vaut jamais « inconnue » ni « connue ».
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final, Protocol

from traderia.control.position_origin import SeenPosition, SignedEntry, seen_position, unnamed
from traderia.core.ports import BrokerOrder, BrokerPosition

HISTORY_MARGIN_SECONDS: Final = 60  # autour de l'ouverture d'une position ; heure du serveur


class OrderHistory(Protocol):
    def history_orders(self, start: int, end: int) -> tuple[BrokerOrder, ...]: ...


def seen_positions(
    broker: OrderHistory, positions: Sequence[BrokerPosition], entries: Sequence[SignedEntry]
) -> tuple[SeenPosition, ...]:
    """Ces positions, chacune avec son ordre d'ouverture s'il a fallu le relire. L'historique ne se lit que pour une
    position qu'aucune entrée ne nomme."""
    openings = _openings(broker, unnamed(positions, entries))
    return tuple(seen_position(position, openings.get(position.identifier)) for position in positions)


def _openings(broker: OrderHistory, positions: Sequence[BrokerPosition]) -> dict[int, BrokerOrder]:
    if not positions:
        return {}
    opened = [position.open_time_msc // 1000 for position in positions]
    orders = broker.history_orders(min(opened) - HISTORY_MARGIN_SECONDS, max(opened) + HISTORY_MARGIN_SECONDS)
    wanted = {position.identifier for position in positions}
    return {order.ticket: order for order in orders if order.ticket in wanted}


__all__ = ["HISTORY_MARGIN_SECONDS", "OrderHistory", "seen_positions"]
