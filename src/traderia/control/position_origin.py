"""D'où vient une position ouverte ? (ADR 0048, amendement 2, partie A, points 2 à 4)

Une absence se prouve en deux lectures. Mais une position encore ouverte est peut-être celle que l'on cherche, rouverte
par le serveur sous d'autres numéros. Elle est une **autre** position seulement si le programme sait de quelle autre
entrée signée elle vient :

- par le numéro que le courtier a rendu pour cette entrée : c'est l'identifiant de la position ;
- ou, si cette réponse s'est perdue, par son ordre d'ouverture relu chez le courtier : notre commentaire, et le même
  symbole, le même sens, le même volume et le même stop. Jamais par la position : son stop et son volume changent.
  Les transactions de cet ordre doivent aussi nommer cette position ; sans elles, rien n'est prouvé.

Pour l'entrée de la position cherchée, le moindre signe suffit : le numéro, ou le seul commentaire. Si l'on ne sait pas
de quelle entrée vient la position cherchée, aucune position ouverte n'est reconnue comme une autre. Tout le reste est
inconnu, et retient : une position ouverte à la main, un ordre introuvable, une lecture sans numéros.

Fonctions pures.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from traderia.core.contracts.enums import Side
from traderia.core.ids import order_comment
from traderia.core.order_comments import NAMES_THE_COMMAND, classify_comment
from traderia.core.ports import BrokerDeal, BrokerOrder, BrokerPosition, DealEntryRaw

from .position_identity import PositionNumbers, is_same, numbers_of


class SignedEntry(Protocol):
    """Une entrée signée du compte. ``order_tickets`` : les numéros d'ordre que le courtier a rendus pour elle ; vide
    si sa réponse s'est perdue."""

    @property
    def command_id(self) -> UUID: ...
    @property
    def symbol(self) -> str: ...
    @property
    def side(self) -> Side: ...
    @property
    def volume_lots(self) -> Decimal: ...
    @property
    def stop_loss(self) -> Decimal: ...
    @property
    def order_tickets(self) -> frozenset[int]: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class SeenPosition:
    """Une position lue ; son ordre d'ouverture et les transactions de cet ordre, s'il a fallu les relire."""

    numbers: PositionNumbers
    comment: str = ""
    opening: BrokerOrder | None = None
    deals: tuple[BrokerDeal, ...] = ()


def seen_position(
    position: BrokerPosition, opening: BrokerOrder | None = None, deals: tuple[BrokerDeal, ...] = ()
) -> SeenPosition:
    return SeenPosition(numbers=numbers_of(position), comment=position.comment, opening=opening, deals=deals)


@dataclass(frozen=True, slots=True, kw_only=True)
class Sought:
    """Les positions que l'on croit disparues, et toutes les entrées signées du compte."""

    positions: tuple[frozenset[int], ...]  # pour chacune, tous les numéros qu'on lui connaît
    entries: tuple[SignedEntry, ...]

    @property
    def numbers(self) -> frozenset[int]:
        return frozenset(number for one in self.positions for number in one)

    def absent_from(self, positions: Iterable[SeenPosition]) -> bool:
        """Aucune position lue n'est l'une d'elles, ni ne pourrait l'être."""
        return not self.maybe_in(positions)

    def maybe_in(self, positions: Iterable[SeenPosition]) -> tuple[SeenPosition, ...]:
        """Les positions lues qui sont, ou sont peut-être, l'une de celles que l'on cherche."""
        if not self.positions:
            return ()
        own = [entry for entry in self.entries if entry.order_tickets & self.numbers]
        others = [entry for entry in self.entries if not entry.order_tickets & self.numbers]
        traced = all(any(one & entry.order_tickets for entry in own) for one in self.positions)
        return tuple(
            seen
            for seen in positions
            if is_same(self.numbers, seen.numbers)
            or not traced
            or any(_might_come_from(entry, seen) for entry in own)
            or not any(_comes_from(entry, seen) for entry in others)
        )


def _ours(comment: str, entry: SignedEntry) -> bool:
    return classify_comment(comment, order_comment(entry.command_id)) in NAMES_THE_COMMAND


def _might_come_from(entry: SignedEntry, seen: SeenPosition) -> bool:
    comments = [seen.comment] if seen.opening is None else [seen.comment, seen.opening.comment]
    return bool(entry.order_tickets & {seen.numbers.ticket, seen.numbers.identifier}) or any(
        _ours(comment, entry) for comment in comments
    )


def _comes_from(entry: SignedEntry, seen: SeenPosition) -> bool:
    if entry.order_tickets:
        return seen.numbers.identifier in entry.order_tickets
    opening = seen.opening
    return (
        opening is not None
        and opening.ticket == seen.numbers.identifier
        and _ours(opening.comment, entry)
        and (opening.symbol, opening.order_type.side, opening.volume_initial, opening.stop_loss)
        == (entry.symbol, entry.side, entry.volume_lots, entry.stop_loss)
        and _opened_by_that_order(opening, seen)
    )


def _opened_by_that_order(opening: BrokerOrder, seen: SeenPosition) -> bool:
    """Les transactions de l'ordre ouvrent toutes cette position. Aucune lue : rien n'est prouvé."""
    own = [deal for deal in seen.deals if deal.order_ticket == opening.ticket]
    return bool(own) and all(
        (deal.entry_raw, deal.position_ticket) == (int(DealEntryRaw.IN), seen.numbers.identifier) for deal in own
    )


def unnamed(positions: Sequence[BrokerPosition], entries: Iterable[SignedEntry]) -> tuple[BrokerPosition, ...]:
    """Positions dont aucun numéro rendu par le courtier ne dit l'entrée : leur ordre d'ouverture est à relire."""
    known = frozenset(number for entry in entries for number in entry.order_tickets)
    return tuple(position for position in positions if position.identifier not in known)


__all__ = ["SeenPosition", "SignedEntry", "Sought", "seen_position", "unnamed"]
