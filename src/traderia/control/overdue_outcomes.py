"""Position sans stop dont l'entrée reste sans issue : est-elle sûrement la nôtre ? (ADR 0058, § 8 ; décision du
propriétaire).

Une issue inconnue sans fin retiendrait sans fin la fermeture d'une position que rien ne protège. Passé ``PATIENCE``,
elle se ferme donc aussi. Le numéro magique ne suffit plus alors : il dit que l'ordre portait notre numéro, pas quelle
entrée l'a ouvert. **Toutes** ces conditions sont exigées, sinon elle attend, avec son alerte :

1. notre numéro magique, jamais 0 (``StopWatch``) ;
2. une entrée du compte sans issue connue, du même symbole et du même sens ;
3. un volume qui ne dépasse pas celui de cette entrée ;
4. une position absente de la liste prise juste avant l'envoi, et dont l'identifiant n'est à aucune autre entrée. Liste
   inconnue : la condition n'est pas prouvée ;
5. chaque position du programme encore inexpliquée, sur tout le compte, avec ou sans stop, a sa propre entrée qui peut
   l'expliquer. Une entrée exécutée dont le numéro s'est perdu en explique une aussi, sauf si son volume ou sa liste,
   quand ils sont connus, disent le contraire.

L'issue de l'entrée reste inconnue : rien ne se renvoie, et les entrées restent fermées.

Pur : aucune lecture, aucune horloge.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import timedelta
from decimal import Decimal
from typing import Final, Protocol

from traderia.core.contracts.enums import Side
from traderia.core.ports import BrokerPosition

PATIENCE: Final = timedelta(seconds=60)
"""Durée sur l'horloge sans recul du poste, depuis la première lecture sans stop. Un redémarrage la remet à zéro."""


class Entry(Protocol):
    @property
    def symbol(self) -> str: ...

    @property
    def side(self) -> Side: ...

    @property
    def unsettled(self) -> bool: ...

    @property
    def executed(self) -> bool: ...

    @property
    def numbers(self) -> frozenset[int]: ...

    @property
    def volume(self) -> Decimal | None: ...

    @property
    def numbers_before(self) -> frozenset[int] | None: ...


def surely_ours(entries: Iterable[Entry], ours: Sequence[BrokerPosition]) -> frozenset[int]:
    """Identifiants des positions qu'une entrée sans issue explique sous ces conditions. ``ours`` : toutes les positions
    à notre numéro magique, avec ou sans stop."""
    known = tuple(entries)
    named = {one.identifier: [entry for entry in known if one.identifier in entry.numbers] for one in ours}
    nameless = [one for one in ours if not named[one.identifier]]
    free = [entry for entry in known if not entry.numbers and (entry.unsettled or entry.executed)]
    if not _each_has_its_own(nameless, free):
        return frozenset()
    alone = {one.identifier: named[one.identifier][0] for one in ours if len(named[one.identifier]) == 1}
    found = {one.identifier for one in ours if one.identifier in alone and _proves(alone[one.identifier], one)}
    for one in nameless:
        others = [other for other in nameless if other is not one]
        for entry in free:
            if _proves(entry, one) and _each_has_its_own(others, [other for other in free if other is not entry]):
                found.add(one.identifier)
                break
    return frozenset(found)


def _proves(entry: Entry, held: BrokerPosition) -> bool:
    """Conditions 2 à 4 : une entrée sans issue, dont le volume et la liste sont connus et ne contredisent rien."""
    return entry.unsettled and entry.volume is not None and entry.numbers_before is not None and _may_open(entry, held)


def _may_open(entry: Entry, held: BrokerPosition) -> bool:
    before = entry.numbers_before or frozenset()
    return (
        (entry.symbol, entry.side) == (held.symbol, held.side)
        and (entry.volume is None or held.volume <= entry.volume)
        and before.isdisjoint({held.ticket, held.identifier})
    )


def _explains(entry: Entry, held: BrokerPosition) -> bool:
    return _proves(entry, held) if entry.unsettled else _may_open(entry, held)


def _each_has_its_own(positions: Sequence[BrokerPosition], entries: Sequence[Entry]) -> bool:
    """Chaque position a-t-elle une entrée à elle ? Couplage par chaînes augmentantes : l'ordre n'y change rien."""
    owner: dict[int, int] = {}  # rang de l'entrée, rang de la position qu'elle explique

    def placed(position: int, seen: set[int]) -> bool:
        for rank, entry in enumerate(entries):
            if rank in seen or not _explains(entry, positions[position]):
                continue
            seen.add(rank)
            if rank not in owner or placed(owner[rank], seen):
                owner[rank] = position
                return True
        return False

    return all(placed(position, set()) for position in range(len(positions)))


__all__ = ["PATIENCE", "Entry", "surely_ours"]
