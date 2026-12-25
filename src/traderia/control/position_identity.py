"""Reconnaître une position : une seule règle (ADR 0048, amendement 2, partie A).

MetaTrader 5 donne deux numéros à une position. Le **ticket** peut changer pendant sa vie, lors d'une opération du
serveur ; que XM le fasse n'est pas établi (``H-XM-POSITION-TICKET``). L'**identifiant** ne change pas : c'est le numéro
de l'ordre qui l'a ouverte. Le ticket lui est égal tant qu'il n'a pas changé.

- **L'identifiant de la position cherchée a été lu** : lui seul compte. Deux identifiants différents sont deux
  positions, même si elles ont porté le même numéro.
- **Il n'a jamais été lu** : une position lue est celle que l'on cherche si l'un de ses deux numéros est l'un de ceux
  que l'on connaît. Un premier ticket noté sans son identifiant est peut-être l'identifiant de la position. Se tromper
  dans ce sens dit « présente » : une sortie reste due, rien ne se libère.

Deux positions pour une seule recherche sont un doute, que l'appelant traite.

Fonctions pures. Une position rouverte par le serveur sous deux numéros neufs n'est pas reconnue ici : son ordre
d'ouverture la rattache, ou non, à une entrée signée.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from traderia.core.ports import BrokerPosition


class AmbiguousPositionError(RuntimeError):
    """Deux positions lues répondent aux mêmes numéros : impossible chez MetaTrader 5, donc aucune n'est visée."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PositionNumbers:
    """Les deux numéros d'une position ouverte, lus ensemble."""

    ticket: int
    identifier: int

    @property
    def renumbered(self) -> bool:
        return self.ticket != self.identifier


def numbers_of(position: BrokerPosition) -> PositionNumbers:
    return PositionNumbers(ticket=position.ticket, identifier=position.identifier)


def known_numbers(ticket: int, identifier: int | None) -> frozenset[int]:
    return frozenset({ticket}) if identifier is None else frozenset({ticket, identifier})


def is_same(known: frozenset[int], read: PositionNumbers, identifier: int | None = None) -> bool:
    """``identifier`` : celui de la position cherchée, s'il a été lu."""
    if identifier is not None:
        return read.identifier == identifier
    return read.ticket in known or read.identifier in known


def is_present(
    known: frozenset[int],
    tickets: frozenset[int],
    numbers: Iterable[PositionNumbers],
    identifier: int | None = None,
) -> bool:
    """La position est-elle dans cette lecture complète ? ``numbers`` vide : lecture faite avant cette règle, jugée sur
    ses seuls tickets."""
    seen = tuple(numbers)
    if identifier is not None and seen:
        return any(is_same(known, read, identifier) for read in seen)
    return bool(known & tickets) or any(is_same(known, read) for read in seen)


def matching(
    known: frozenset[int], positions: Iterable[BrokerPosition], identifier: int | None = None
) -> tuple[BrokerPosition, ...]:
    """Les positions lues qui répondent à ces numéros : aucune, une, ou plusieurs si la lecture est douteuse."""
    return tuple(position for position in positions if is_same(known, numbers_of(position), identifier))


def the_one(
    known: frozenset[int], positions: Iterable[BrokerPosition], identifier: int | None = None
) -> BrokerPosition | None:
    """La position lue qui répond à ces numéros ; ``AmbiguousPositionError`` s'il y en a plusieurs."""
    found = matching(known, positions, identifier)
    if len(found) > 1:
        raise AmbiguousPositionError("plusieurs positions lues pour une seule recherche")
    return found[0] if found else None


__all__ = [
    "AmbiguousPositionError",
    "PositionNumbers",
    "is_present",
    "is_same",
    "known_numbers",
    "matching",
    "numbers_of",
    "the_one",
]
