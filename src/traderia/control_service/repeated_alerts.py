"""Une alerte se dit tout de suite, à chaque changement, puis toutes les cinq minutes tant qu'elle dure.

Pour une position que le programme ne ferme pas, l'alerte est la seule protection : dite une fois, elle se perd.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Final

REPEAT: Final = timedelta(minutes=5)


class RepeatedAlerts:
    """Un seul fil. ``monotonic`` : une horloge sans recul."""

    def __init__(self, monotonic: Callable[[], float]) -> None:
        self._monotonic = monotonic
        self._said: dict[str, tuple[object, float]] = {}

    def due(self, event: str, about: object = None) -> bool:
        """Faut-il le dire maintenant ? ``about`` : ce dont il parle ; un changement se dit aussitôt."""
        now = self._monotonic()
        said = self._said.get(event)
        if said is not None and said[0] == about and now - said[1] < REPEAT.total_seconds():
            return False
        self._said[event] = (about, now)
        return True

    def over(self, event: str) -> bool:
        """C'est fini. ``True`` : cela avait été dit."""
        return self._said.pop(event, None) is not None


__all__ = ["REPEAT", "RepeatedAlerts"]
