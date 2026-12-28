"""Ce que le compte portait juste avant l'envoi d'une entrée, écrit avec « j'envoie ».

Quand la réponse du courtier se perd, un numéro déjà présent avant l'envoi ne peut pas être celui de l'entrée. Encore
faut-il l'avoir noté : la liste s'écrit dans la même ligne que ``SENDING``, donc elle survit à un arrêt du programme.

- **Complète** : tous les ordres en attente et toutes les positions du compte, étrangers compris, avec les deux numéros
  de chaque position.
- **Les ordres d'abord** : un ordre en attente qui s'exécute entre les deux lectures est dans la première, sous le
  numéro qui deviendra l'identifiant de sa position.
- **Attestée** (``attested_positions.prove_read``) : terminal relié avant et après, même session, même compte, même
  bail, aucun ticket en double, et une liste vide seulement avec une marge utilisée nulle. Juste après une connexion,
  le terminal peut rendre zéro position alors que le compte en porte : écrite, cette liste vide prouverait à tort
  qu'une vieille position est neuve.
- **Obligatoire pour une entrée** : sans cette lecture, elle ne part pas, et le refus est certain. L'échéance se vérifie
  après.
- **Jamais pour une sortie** : elle ne lit pas cette liste et ne l'attend pas.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Protocol
from uuid import UUID

from traderia.core.contracts import OrderCommand
from traderia.core.ports import BrokerOrder, BrokerPosition

from .attested_positions import AttestedAccount, prove_read


class OpenReader(AttestedAccount, Protocol):
    def open_orders(self) -> tuple[BrokerOrder, ...]: ...

    def positions(self) -> tuple[BrokerPosition, ...]: ...


class StartJournal(Protocol):
    def start_entry(self, command_id: UUID, reason: str, numbers_before: frozenset[int]) -> None:
        """Écrit ``PENDING -> SENDING`` et la liste, ensemble ou pas du tout. Mêmes erreurs que ``move``."""
        ...


class EntryStart:
    """``lease`` rend la génération du bail tenu, et lève s'il ne l'est pas."""

    def __init__(self, broker: OpenReader, journal: StartJournal, *, lease: Callable[[], int]) -> None:
        self._broker = broker
        self._journal = journal
        self._lease = lease

    def numbers(self) -> frozenset[int]:
        (orders, positions), _ = prove_read(
            self._broker, lease=self._lease, read=self._held, positions=lambda found: found[1]
        )
        return frozenset(
            {order.ticket for order in orders}
            | {position.ticket for position in positions}
            | {position.identifier for position in positions}
        )

    def _held(self) -> tuple[tuple[BrokerOrder, ...], tuple[BrokerPosition, ...]]:
        return self._broker.open_orders(), self._broker.positions()

    def write(self, command: OrderCommand, reason: str, numbers: frozenset[int]) -> None:
        self._journal.start_entry(command.command_id, reason, numbers)


__all__ = ["EntryStart", "OpenReader", "StartJournal"]
