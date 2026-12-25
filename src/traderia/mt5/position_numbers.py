"""Tous les numéros de la position dont on déplace le stop (ADR 0048, amendement 2, partie A, point 6).

Un déplacement de stop sans issue retient tout autre déplacement sur la même position : l'ancien pourrait encore élargir
le stop. Le courtier peut changer le ticket entre les deux. On cherche donc sous tous ses numéros :

- ceux que le courtier donne aujourd'hui : le ticket, et l'identifiant, qui ne change pas ;
- les tickets d'avant, que la base garde (``tia.position_tickets``) : l'émetteur y écrit la paire dans la transaction
  qui signe une commande sous un ticket changé.

Le verrou et le délai entre deux déplacements valent pour la position entière. Le stop du courtier reste en place dans
les deux cas qui **refusent** le déplacement :

- **un ticket changé que la base ne connaît pas** : parti sans sa trace, il ne se retrouverait plus après un second
  changement ;
- **une position absente de la lecture** : la liste peut être vide avant la synchronisation (``H-XM-POSITIONS-SYNC``).
  La préparation relit plus tard : elle pourrait la voir et laisser partir un déplacement cherché sous un seul numéro.

Aucune sortie ne lit rien d'ici.

**Au service qui déplacera des stops** : donner ``PositionNumbersReader`` au répartiteur, avec
``storage.db.position_numbers.PgRecordedNumbers``. Sans lui, un déplacement ne se cherche que sous son ticket, sans que
rien le dise : un essai de la composition doit vérifier que le vrai lecteur est branché.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass

from traderia.control.position_identity import the_one
from traderia.core.ports import BrokerPosition


@dataclass(frozen=True, slots=True, kw_only=True)
class KnownPosition:
    identifier: int  # le même sous tous les tickets : verrou commun
    numbers: frozenset[int]
    doubt: str = ""  # pourquoi le déplacement ne peut pas partir ; vide : tous les numéros sont connus


type PositionReader = Callable[[str, int], KnownPosition]
"""``(account_ref, position_ticket)``. Une exception : lecture impossible, donc refus du déplacement."""

type RecordedNumbers = Callable[[str, frozenset[int]], frozenset[tuple[int, int]]]
"""``(account_ref, numbers)`` : paires (ticket, identifiant) écrites en base pour toute position qui porte l'un de ces
numéros. Une exception : lecture impossible."""


def only_its_ticket(_account_ref: str, position_ticket: int) -> KnownPosition:
    return KnownPosition(identifier=position_ticket, numbers=frozenset({position_ticket}))


class PositionNumbersReader:
    """Une lecture du courtier, puis une de la base."""

    def __init__(self, positions: Callable[[], Iterable[BrokerPosition]], recorded: RecordedNumbers) -> None:
        self._positions = positions
        self._recorded = recorded

    def __call__(self, account_ref: str, position_ticket: int) -> KnownPosition:
        asked = frozenset({position_ticket})
        held = the_one(asked, self._positions())  # plusieurs positions : exception
        seen = asked if held is None else asked | {held.ticket, held.identifier}
        pairs = self._recorded(account_ref, seen)
        return KnownPosition(
            identifier=position_ticket if held is None else held.identifier,
            numbers=seen | {number for pair in pairs for number in pair},
            doubt=_doubt(held, pairs),
        )


def _doubt(held: BrokerPosition | None, pairs: frozenset[tuple[int, int]]) -> str:
    if held is None:
        return "position non lue"
    if held.ticket == held.identifier or (held.ticket, held.identifier) in pairs:
        return ""
    return "ticket de la position changé, absent de la base"


__all__ = ["KnownPosition", "PositionNumbersReader", "PositionReader", "RecordedNumbers", "only_its_ticket"]
