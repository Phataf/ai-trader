"""Une lecture qui rend la main au lieu d'attendre le quota.

``RateLimiter.acquire`` dort jusqu'à ce que le quota se libère : jusqu'à une minute. Dans le fil qui ferme les
positions, aucune sortie ne partirait pendant ce temps. ``QuotaPatience`` se donne au limiteur à la place de
``time.sleep``. Dans un bloc ``brief``, une attente trop longue lève ``QuotaBusyError`` : la lecture n'a pas eu lieu, et
sa place n'est pas prise. Le quota du compte et celui du poste passent tous deux par là. Hors du bloc, rien ne change :
une sortie attend sa place, comme aujourd'hui.

Deux secondes suffisent à une preuve entière quand le quota est libre : le débit de l'historique impose environ 0,6
seconde entre deux lectures. **Seule l'attente du quota compte** : une base ou un terminal lents s'ajoutent.

``ReadsMade`` compte ce qui a déjà été lu. Un refus à la première lecture n'a rien coûté : on réessaie au passage
suivant. Un refus plus tard en a payé une pour rien : on attend, sinon chaque place qui se libère repartirait dans la
même première lecture, et la preuve ne finirait jamais.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Final

from traderia.core.ports import BrokerError

BRIEF: Final = timedelta(seconds=2)


class QuotaBusyError(BrokerError):
    """Quota occupé : la lecture n'a pas eu lieu. Ce n'est ni un échec du courtier, ni une réponse. ``wait`` : les
    secondes que le quota demandait ; ``None`` si on ne les connaît pas."""

    def __init__(self, message: str, *, wait: float | None = None) -> None:
        super().__init__(message)
        self.wait = wait


class QuotaPatience:
    """Un seul fil : celui du connecteur."""

    def __init__(self, sleep: Callable[[float], None]) -> None:
        self._sleep = sleep
        self._left: float | None = None  # hors d'un bloc : sans limite

    def __call__(self, seconds: float) -> None:
        if self._left is not None:
            if seconds > self._left:
                raise QuotaBusyError("quota occupé : lecture remise à plus tard", wait=seconds)
            self._left -= seconds
        self._sleep(seconds)

    @contextmanager
    def brief(self) -> Iterator[None]:
        """Toutes les lectures du bloc attendent ensemble ``BRIEF`` au plus."""
        if self._left is not None:
            raise RuntimeError("bloc de lectures brèves déjà ouvert")
        self._left = BRIEF.total_seconds()
        try:
            yield
        finally:
            self._left = None


class ReadsMade:
    """Les lectures d'un essai, une par appel."""

    def __init__(self) -> None:
        self.some = False

    def __call__[T](self, read: Callable[[], T]) -> T:
        found = read()
        self.some = True
        return found


__all__ = ["BRIEF", "QuotaBusyError", "QuotaPatience", "ReadsMade"]
