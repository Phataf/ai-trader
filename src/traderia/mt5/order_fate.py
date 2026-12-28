"""Ce qu'est devenu un ordre d'ouverture qui n'est plus en attente (ADR 0058, § 8 et 9).

Un ordre peut s'exécuter pendant son annulation. Sa position existe alors, avec son stop, et la liste des positions peut
ne pas la montrer encore (``H-XM-POSITIONS-SYNC``). Une liste vide ne suffit donc pas : l'ordre se cherche dans
l'historique, ses transactions donnent sa position, et cette position est ouverte sous nos yeux, ou fermée en entier.

- **Le volume que l'ordre dit avoir exécuté doit égaler la somme de ses transactions.** Sinon, rien n'est prouvé.
- **Un ordre introuvable n'est pas un ordre annulé.** Un état qui n'est pas définitif ne prouve rien non plus.
- **Tout l'historique se demande**, et l'ordre s'y reconnaît par son numéro : rien ne dit si le terminal choisit les
  ordres d'une période par leur heure de pose ou de fin.

Ce module ne lit rien et ne décide rien.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Final

from traderia.core.ports import BrokerDeal, BrokerOrder, BrokerPosition, DealEntryRaw, OrderState

from .xm_settling import FARTHEST_EAST

_OVER: Final = frozenset({OrderState.CANCELED, OrderState.EXPIRED, OrderState.REJECTED, OrderState.FILLED})
_OUT: Final = frozenset({int(DealEntryRaw.OUT), int(DealEntryRaw.OUT_BY)})
_NONE: Final = Decimal(0)


class OrderEnd(StrEnum):
    NOTHING_OPENED = "NOTHING_OPENED"
    POSITION_SEEN = "POSITION_SEEN"  # la lecture des positions la montre
    POSITION_CLOSED = "POSITION_CLOSED"  # ouverte, puis fermée en entier


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderFate:
    end: OrderEnd
    positions: frozenset[int] = frozenset()  # les identifiants qu'elle a ouverts


def whole_history(now: datetime) -> tuple[int, int]:
    """[début, fin) à l'heure du serveur, quel que soit son écart avec l'UTC. ``H-XM-HISTORY-ORDER-TIME``, à mesurer en
    démo : le terminal choisit-il les ordres d'une période par leur heure de pose, ou de fin ?"""
    return 0, int((now + FARTHEST_EAST).timestamp()) + 1


def order_fate(
    ticket: int,
    *,
    history: Iterable[BrokerOrder],
    deals: Iterable[BrokerDeal],
    positions: Iterable[BrokerPosition],
) -> OrderFate | None:
    """``None`` : rien n'est prouvé. ``positions`` : une lecture complète, faite avant l'historique. À mesurer avec
    ``H-XM-HISTORY-ORDER-TIME`` : un ordre annulé sans exécution garde tout son volume dans ``volume_current``. S'il y
    valait zéro, aucun ordre annulé ne serait jamais prouvé."""
    order = next((one for one in history if one.ticket == ticket), None)
    if order is None or order.state not in _OVER:
        return None
    known = tuple(deals)
    opening = [one for one in known if one.order_ticket == ticket and one.entry_raw == int(DealEntryRaw.IN)]
    opened = sum((one.volume for one in opening), _NONE)
    if opened != order.volume_initial - order.volume_current or (order.state is OrderState.FILLED and not opened):
        return None
    if not opened:
        return OrderFate(end=OrderEnd.NOTHING_OPENED)
    born = frozenset(one.position_ticket for one in opening if one.position_ticket is not None)
    if any(one.position_ticket is None for one in opening):
        return None
    if born <= {one.identifier for one in positions}:
        return OrderFate(end=OrderEnd.POSITION_SEEN, positions=born)
    closed = sum((one.volume for one in known if one.position_ticket in born and one.entry_raw in _OUT), _NONE)
    return OrderFate(end=OrderEnd.POSITION_CLOSED, positions=born) if closed == opened else None


__all__ = ["OrderEnd", "OrderFate", "order_fate", "whole_history"]
