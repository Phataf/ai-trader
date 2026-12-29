"""Ce que les ports ont levé pendant un appel, et qui dépasse une seule intention (ADR 0058, § 8).

Le juge, l'émetteur et les lecteurs rattrapent leurs erreurs et en font une lecture en échec. Sans cette note, une base
ou un terminal perdus passeraient pour un simple fait manquant. ``Interruptions`` ne change rien à l'erreur : elle la
note, puis la relève telle quelle. ``runtime.xm_intents`` la remet à zéro à chaque appel et finit en levant la plus
grave.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Final

from traderia.control_service.xm_loop import BaseLostError, ServiceHaltError, TerminalLostError

from .xm_failures import XmFailures

WORST_FIRST: Final[tuple[type[Exception], ...]] = (ServiceHaltError, BaseLostError, TerminalLostError)


class Interruptions:
    """Un seul fil."""

    def __init__(self, failures: XmFailures) -> None:
        self._failures = failures
        self._seen: list[Exception] = []

    def begin(self) -> None:
        self._seen.clear()

    def note(self, error: Exception) -> None:
        found = error if isinstance(error, WORST_FIRST) else self._failures.interruption(error)
        if found is not None:
            self._seen.append(found)

    def noted[**P, T](self, call: Callable[P, T]) -> Callable[P, T]:
        """Le même appel. Son erreur est notée, puis relevée telle quelle."""

        def run(*args: P.args, **kwargs: P.kwargs) -> T:
            try:
                return call(*args, **kwargs)
            except Exception as error:
                self.note(error)
                raise

        return run

    def worst(self) -> Exception | None:
        return min(self._seen, key=_rank, default=None)

    def cut(self) -> bool:
        """Une coupure a été notée depuis le début de l'appel."""
        return bool(self._seen)


def _rank(error: Exception) -> int:
    return next(place for place, kind in enumerate(WORST_FIRST) if isinstance(error, kind))


__all__ = ["WORST_FIRST", "Interruptions"]
