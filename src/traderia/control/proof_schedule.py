"""Quand refaire une preuve qui manque (ADR 0048, amendement 2, partie A ; premier des deux points avant XM).

Un doute peut durer. Le relire à chaque passage prendrait le quota du courtier, pour la même réponse.

- **Question neuve** (positions lues, entrées signées ou numéros d'ordre changés) : tout de suite.
- **Même question, lue en entier** : la réponse serait la même ; une relecture par minute, par prudence.
- **Lecture en échec, ou historique en retard** : après 10, 20 et 40 secondes, puis toutes les 60 secondes.

Un essai refusé faute de quota, avant toute lecture, ne s'écrit pas ici : il reste dû au passage suivant. Refusé après
une première lecture, il compte comme un échec.

Ce module dit seulement quand lire. Il ne dit jamais ce qui est prouvé.
"""

from __future__ import annotations

from collections.abc import Callable, Hashable
from datetime import timedelta
from typing import Final

AGAIN: Final = timedelta(seconds=60)
AFTER_A_FAILURE: Final = (timedelta(seconds=10), timedelta(seconds=20), timedelta(seconds=40))


class ProofSchedule:
    """``monotonic`` : l'horloge sans recul de la boucle. Un seul fil."""

    def __init__(self, monotonic: Callable[[], float]) -> None:
        self._monotonic = monotonic
        self._question: Hashable = None
        self._failures = 0
        self._not_before = 0.0

    def due(self, question: Hashable) -> bool:
        return question != self._question or self._monotonic() >= self._not_before

    def read(self, question: Hashable) -> None:
        """Tout a été lu, quoi que cela ait prouvé."""
        self._plan(question, failures=0, wait=AGAIN)

    def failed(self, question: Hashable) -> None:
        """Rien n'a été lu, ou il manquait quelque chose qui peut encore arriver."""
        failures = self._failures if question == self._question else 0
        self._plan(question, failures=failures + 1, wait=(*AFTER_A_FAILURE, AGAIN)[min(failures, len(AFTER_A_FAILURE))])

    def _plan(self, question: Hashable, *, failures: int, wait: timedelta) -> None:
        self._question, self._failures = question, failures
        self._not_before = self._monotonic() + wait.total_seconds()


__all__ = ["AFTER_A_FAILURE", "AGAIN", "ProofSchedule"]
