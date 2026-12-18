"""Issue d'un stop déplacé ou d'une annulation, établie par lecture (jalon 1.7.2).

La réconciliation (``reconcile``) cherche des exécutions ; ces deux commandes n'en produisent pas. On relit donc la
position ou l'ordre visé. L'état rendu ne dit que ce qui est prouvé :

| Lecture | État | L'entrée au registre |
| --- | --- | --- |
| stop égal au stop demandé | ``SENT`` | se ferme |
| position disparue | ``UNKNOWN`` : le stop a pu être déplacé puis touché | se ferme, rien ne peut plus arriver |
| stop plus serré que demandé | ``UNKNOWN`` : une demande en retard pourrait encore l'élargir | bloque |
| stop plus large, inchangé ou absent | ``UNKNOWN`` | bloque |
| ordre annulé (historique) | ``SENT`` | se ferme |
| ordre exécuté ou expiré (historique) | ``FAILED`` : l'annulation n'a pas eu lieu | se ferme |
| ordre encore ouvert, introuvable ou lectures contradictoires | ``UNKNOWN`` | bloque |

Une entrée qui bloque cesse de bloquer par une nouvelle lecture ou par la décision du propriétaire
(``OwnerResolution``), jamais par un délai ; décidée, elle reste au registre jusqu'à une preuve du courtier (C11).
L'appelant ne transmet que des lectures réussies : une lecture impossible n'est pas une absence.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Final

from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus, ManagementAction, Side
from traderia.core.ports import BrokerOrder, BrokerPosition, OrderState

_PROVEN: Final = frozenset({CommandStatus.SENT, CommandStatus.FAILED})


@dataclass(frozen=True, slots=True, kw_only=True)
class Settlement:
    status: CommandStatus  # SENT, FAILED ou UNKNOWN
    closes: bool  # l'entrée au registre des issues inconnues cesse de bloquer
    reason: str

    def __post_init__(self) -> None:
        if self.status not in _PROVEN | {CommandStatus.UNKNOWN}:
            raise ValueError("une lecture établit SENT ou FAILED, ou laisse UNKNOWN")
        if self.status in _PROVEN and not self.closes:
            raise ValueError("closes : une issue prouvée ferme toujours l'entrée")


def _proven(status: CommandStatus, reason: str) -> Settlement:
    return Settlement(status=status, closes=True, reason=reason)


def _open(reason: str) -> Settlement:
    return Settlement(status=CommandStatus.UNKNOWN, closes=False, reason=reason)


def _find_position(command: ManagementCommand, positions: Iterable[BrokerPosition]) -> BrokerPosition | None:
    return next((p for p in positions if p.ticket == command.position_ticket), None)


def settle_stop_move(command: ManagementCommand, positions: Iterable[BrokerPosition]) -> Settlement:
    """``positions`` : toutes les positions du compte, lues après l'envoi."""
    if command.action is not ManagementAction.MOVE_STOP or command.new_stop_loss is None:
        raise ValueError("cette lecture n'établit que l'issue d'un MOVE_STOP")
    position = _find_position(command, positions)
    if position is None:
        return Settlement(
            status=CommandStatus.UNKNOWN, closes=True, reason="position disparue : le stop ne peut plus changer"
        )
    if position.symbol != command.symbol or position.side is not command.position_side:
        return _open("la position lue contredit la commande (symbole ou côté)")
    if position.stop_loss is None:
        return _open("position sans stop")
    if position.stop_loss == command.new_stop_loss:
        return _proven(CommandStatus.SENT, "stop constaté au niveau demandé")
    if (position.stop_loss > command.new_stop_loss) is (position.side is Side.BUY):
        return _open("stop déjà plus serré que demandé : une demande en retard pourrait encore l'élargir")
    return _open("stop plus large que demandé : déplacement non constaté")


def settle_cancellation(
    command: ManagementCommand, open_orders: Iterable[BrokerOrder], history: Iterable[BrokerOrder]
) -> Settlement:
    """``open_orders`` et ``history`` : ordres en attente et historique du compte, lus après l'envoi."""
    if command.action is not ManagementAction.CANCEL_PENDING:
        raise ValueError("cette lecture n'établit que l'issue d'un CANCEL_PENDING")
    still_open = any(o.ticket == command.order_ticket for o in open_orders)
    past = next((o for o in history if o.ticket == command.order_ticket), None)
    if still_open:
        return _open(
            "ordre encore en attente" if past is None else "ordre lu à la fois en attente et dans l'historique"
        )
    if past is None:
        return _open("ordre introuvable")
    if past.state is OrderState.CANCELED:
        return _proven(CommandStatus.SENT, "ordre constaté annulé")
    if past.state in (OrderState.FILLED, OrderState.EXPIRED):
        return _proven(CommandStatus.FAILED, f"ordre terminé sans annulation : {past.state.name}")
    return _open(f"état de l'ordre inattendu dans l'historique : {past.state.name}")
