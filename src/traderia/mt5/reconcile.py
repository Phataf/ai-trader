"""Réconciliation d'un envoi à l'issue inconnue : retrouver chez le courtier ce qu'a produit la commande, par son
commentaire ``order_comment(command_id)`` et le numéro magique, avant toute nouvelle tentative (jamais de renvoi).

On cherche dans les positions ouvertes, les ordres en attente, l'historique des ordres et des transactions sur une
fenêtre d'heure du serveur. Résultat :

- ``FOUND`` : au moins une trace ; la commande a été transmise (exécutée, enregistrée ou refusée par le serveur) ;
- ``NOT_FOUND`` : aucune trace dans la fenêtre consultée ; la fenêtre est rendue, car une absence n'est une preuve que
  sur ce qui a été cherché (l'historique peut arriver en retard) ;
- ``AMBIGUOUS`` : traces sous plusieurs positions ou plusieurs ordres d'ouverture : intervention humaine.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from traderia.core.ports import BrokerDeal, BrokerOrder, BrokerPort, BrokerPosition


class ReconcileStatus(StrEnum):
    FOUND = "FOUND"
    NOT_FOUND = "NOT_FOUND"
    AMBIGUOUS = "AMBIGUOUS"


@dataclass(frozen=True, slots=True)
class ReconcileResult:
    status: ReconcileStatus
    comment: str
    window_start: int  # heure du serveur, secondes
    window_end: int
    positions: tuple[BrokerPosition, ...] = ()
    open_orders: tuple[BrokerOrder, ...] = ()
    history_orders: tuple[BrokerOrder, ...] = ()
    deals: tuple[BrokerDeal, ...] = ()


def reconcile(port: BrokerPort, *, comment: str, magic: int, window_start: int, window_end: int) -> ReconcileResult:
    if not comment or window_end <= window_start:
        raise ValueError("commentaire non vide et fenêtre [début, fin) non vide")
    positions = port.positions(magic=magic, comment=comment)
    open_orders = port.open_orders(magic=magic, comment=comment)
    history_orders = port.history_orders(window_start, window_end, magic=magic, comment=comment)
    deals = port.history_deals(window_start, window_end, magic=magic, comment=comment)
    found = (positions, open_orders, history_orders, deals)
    if not any(found):
        status = ReconcileStatus.NOT_FOUND
    else:
        position_ids = {p.identifier for p in positions} | {
            d.position_ticket for d in deals if d.position_ticket is not None
        }
        order_tickets = {o.ticket for o in open_orders} | {o.ticket for o in history_orders}
        ambiguous = len(position_ids) > 1 or len(order_tickets) > 1
        status = ReconcileStatus.AMBIGUOUS if ambiguous else ReconcileStatus.FOUND
    return ReconcileResult(
        status=status,
        comment=comment,
        window_start=window_start,
        window_end=window_end,
        positions=positions,
        open_orders=open_orders,
        history_orders=history_orders,
        deals=deals,
    )
