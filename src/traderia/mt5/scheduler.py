"""Ordonnanceur à priorités du fil unique d'appel au terminal (ADR 0003) : commandes, puis réconciliation, puis
collecte, puis travaux de fond.

- Un seul fil exécute les appels (``serve``) ; les autres fils soumettent un travail et reçoivent un ``Future``.
- Un travail déclare la catégorie de requête et le symbole de son appel : l'ordonnanceur ne lance que les travaux dont
  le budget (``RateLimiter``) est disponible MAINTENANT, de sorte qu'un travail de collecte en attente de budget ne
  bloque jamais une commande (pas d'attente en tête de file). Un travail = un appel au terminal (règle d'usage).
- Garde des commandes : si une commande attend son budget pour moins de ``command_hold_seconds``, aucun travail de
  priorité inférieure n'est lancé entre-temps, pour ne pas la retarder.
- Aucun travail n'est interrompu une fois lancé (l'appel MT5 ne s'interrompt pas). À la fermeture, les travaux jamais
  lancés sont annulés par ``SchedulerClosedError`` : pour eux, l'absence de transmission est certaine.
"""

from __future__ import annotations

import itertools
import threading
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from enum import IntEnum
from typing import Any, Final

from traderia.core.contracts.enums import RequestCategory
from traderia.core.ports import BrokerDisconnectedError

from .rate_limit import RateLimiter

DEFAULT_COMMAND_HOLD_SECONDS: Final = 2.0
_IDLE_WAIT_SECONDS: Final = 1.0


class CallPriority(IntEnum):
    COMMAND = 0  # order_check, order_send et les lectures qu'une commande exige
    RECONCILIATION = 1  # retrouver l'effet d'une issue inconnue, revérifier après reconnexion
    COLLECTION = 2  # ticks, barres, transactions
    BACKGROUND = 3  # catalogue, découverte, travaux lourds


class SchedulerClosedError(BrokerDisconnectedError):
    """Travail annulé avant d'être lancé (ordonnanceur fermé) : rien n'a été transmis, et c'est certain."""


@dataclass(order=True)
class _Job:
    priority: CallPriority
    seq: int
    category: RequestCategory = field(compare=False)
    symbol: str | None = field(compare=False)
    fn: Callable[[], Any] = field(compare=False)
    future: Future[Any] = field(compare=False)


class PriorityCallScheduler:
    """File à priorités, sans fil propre : ``serve`` tourne dans le fil d'appel du connecteur."""

    def __init__(
        self,
        limiter: RateLimiter,
        *,
        command_hold_seconds: float = DEFAULT_COMMAND_HOLD_SECONDS,
    ) -> None:
        self._limiter = limiter
        self._hold = command_hold_seconds
        self._jobs: list[_Job] = []
        self._seq = itertools.count()
        self._cv = threading.Condition()
        self._closed = False

    def submit[T](
        self,
        priority: CallPriority,
        category: RequestCategory,
        fn: Callable[[], T],
        *,
        symbol: str | None = None,
    ) -> Future[T]:
        future: Future[T] = Future()
        with self._cv:
            if self._closed:
                future.set_exception(SchedulerClosedError("ordonnanceur fermé : travail non lancé"))
                return future
            self._jobs.append(_Job(priority, next(self._seq), category, symbol, fn, future))
            self._jobs.sort()
            self._cv.notify_all()
        return future

    @property
    def pending(self) -> int:
        with self._cv:
            return len(self._jobs)

    def _select(self) -> tuple[_Job | None, float]:
        """Travail à lancer maintenant, sinon durée d'attente avant le prochain budget disponible."""
        shortest = _IDLE_WAIT_SECONDS
        self._jobs = [job for job in self._jobs if not job.future.cancelled()]
        for job in self._jobs:
            wait = self._limiter.wait_seconds(job.category, job.symbol)
            if wait <= 0.0:
                return job, 0.0
            shortest = min(shortest, wait)
            if job.priority is CallPriority.COMMAND and wait <= self._hold:
                return None, wait  # rien de moins prioritaire ne passe devant une commande imminente
        return None, shortest

    def run_ready(self) -> bool:
        """Lance au plus un travail prêt, dans le fil appelant ; ``False`` si aucun ne l'est."""
        with self._cv:
            job, _ = self._select()
            if job is None:
                return False
            self._jobs.remove(job)
        if job.future.set_running_or_notify_cancel():
            try:
                job.future.set_result(job.fn())
            except Exception as exc:  # relayée telle quelle à qui a soumis le travail
                job.future.set_exception(exc)
        return True

    def serve(self, stop: threading.Event) -> None:
        """Boucle du fil d'appel : lance les travaux prêts, dort jusqu'au prochain budget ou à une soumission."""
        while not stop.is_set():
            if self.run_ready():
                continue
            with self._cv:
                if self._closed:
                    return
                _, wait = self._select()
                self._cv.wait(timeout=wait)

    def close(self) -> None:
        """Refuse les soumissions et annule les travaux jamais lancés (aucune transmission, c'est certain)."""
        with self._cv:
            self._closed = True
            jobs, self._jobs = self._jobs, []
            self._cv.notify_all()
        for job in jobs:
            if job.future.set_running_or_notify_cancel():
                job.future.set_exception(SchedulerClosedError("ordonnanceur fermé : travail non lancé"))
