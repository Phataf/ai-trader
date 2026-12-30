"""Les lectures qu'une fermeture demande, et qui leur ouvre la réserve des sorties (ADR 0024, amendements 1 et 2).

Deux moments, deux déclarants, jamais un appelant :

- ``signed`` : une commande signée qui déclare une sortie (``rate_limit.declares_exit``). Amendement 1 ;
- ``due`` : avant la signature, une sortie que le carnet du contrôle tient pour due (``ExitBook.open_duties``).
  Amendement 2. Ni une stratégie ni l'agent n'atteignent ce module.

``room_for_a_close`` se demande **avant la première lecture** : une fermeture commencée sans assez de places prendrait
des lectures pour rien, à la place des autres. Seule compte la minute glissante : le débit, lui, ne fait attendre que
quelques dixièmes de seconde.

``seconds_before_preparing`` dit quand l'envoi demandera sa place : après des lectures qui prennent elles aussi du
temps.
"""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from typing import Final, Protocol

from traderia.control.exits import ExitDuty
from traderia.core.contracts.enums import RequestCategory

from .dispatch import Command

READS_OF_A_CLOSE: Final = 11
"""Demandes d'information d'une fermeture qui part, dans l'ordre : positions, ordres et caractéristiques avant de
signer ; compte et liaison ; compte, positions et caractéristiques ; compte et liaison ; liaison, juste avant l'appel.
Un essai les compte dans le service assemblé."""

READS_BEFORE_PREPARING: Final = 5
"""Parmi elles, celles d'avant la préparation : positions, ordres et caractéristiques, puis compte et liaison. La
préparation attend ensuite la place de l'envoi, dans son bloc bref."""

READS_LEFT_AT_SIGNING: Final = 3
"""De ces cinq, celles qui restent quand la place se redemande, juste avant de signer."""

SENDS_KEPT_AT_MOST: Final = 6
"""Places d'envoi de la minute que les nouveaux essais laissent au plus, sur les neuf du connecteur : il leur en reste
toujours trois."""


class ExitReads(Protocol):
    """Le bloc où les lectures prennent la réserve. Aucun bloc ne s'ouvre dans un autre."""

    def signed(self, command: Command) -> AbstractContextManager[None]:
        """``Mt5Broker.exit_reads`` : sans effet si la commande ne déclare pas une sortie, ou est mal signée."""
        ...

    def due(self, duty: ExitDuty) -> AbstractContextManager[None]:
        """``Mt5Broker.due_exit_reads``."""
        ...


class Places(Protocol):
    @property
    def journal_unread(self) -> bool: ...

    def minute_places(self, category: RequestCategory, *, for_exit: bool = False) -> int: ...

    def least_seconds(self, category: RequestCategory, requests: int, *, for_exit: bool = False) -> float: ...


def room_for_a_close(places: Places) -> bool:
    """Toute une fermeture tient dans la minute. Jamais pendant le blocage d'un journal des quotas illisible : le prix
    n'a pas de réserve, donc rien ne partirait (amendement 2, règle 8)."""
    if places.journal_unread:
        return False
    return places.minute_places(RequestCategory.INFO, for_exit=True) >= READS_OF_A_CLOSE


def leaves_room(places: Places, untried: int) -> bool:
    """Le nouvel essai d'une fermeture déjà refusée laisse une place d'envoi, dans la minute, à chaque position dont
    aucune fermeture n'est encore signée (``untried``)."""
    return places.minute_places(RequestCategory.TRADE, for_exit=True) > min(untried, SENDS_KEPT_AT_MOST)


def seconds_before_preparing(places: Places, reads: int) -> float:
    """Ce que ces lectures prendront **au moins** avant la préparation. Un minimum, lu dans le limiteur : avec une
    moyenne, une commande serait signée trop tôt, refusée dans le bloc bref, puis comptée comme un échec."""
    return places.least_seconds(RequestCategory.INFO, reads, for_exit=True)


class NothingCounted:
    """Pour le courtier factice, qui ne compte aucune lecture : aucun bloc n'a d'effet."""

    def signed(self, command: Command) -> AbstractContextManager[None]:
        return nullcontext()

    def due(self, duty: ExitDuty) -> AbstractContextManager[None]:
        return nullcontext()


__all__ = [
    "READS_BEFORE_PREPARING",
    "READS_LEFT_AT_SIGNING",
    "READS_OF_A_CLOSE",
    "SENDS_KEPT_AT_MOST",
    "ExitReads",
    "NothingCounted",
    "Places",
    "leaves_room",
    "room_for_a_close",
    "seconds_before_preparing",
]
