"""Ordonnanceur à priorités du fil unique d'appel au terminal (ADR 0003).

Rangs, du plus urgent au moins urgent :

0. commandes qui RÉDUISENT le risque (fermeture, annulation d'un ordre en attente, stop posé ou resserré) ;
1. réconciliation (une nouvelle entrée ne passe jamais devant la réconciliation d'une issue inconnue) ;
2. commandes qui AUGMENTENT le risque (entrées, ordres en attente) ;
3. collecte ; 4. travaux de fond.

- Un travail déclare la catégorie de requête et le symbole de son appel : l'ordonnanceur ne lance que les travaux dont
  le budget (``RateLimiter``) est disponible MAINTENANT ; un travail sans budget ne bloque pas les autres. Un travail =
  un appel au terminal (règle d'usage).
- Garde des commandes : si une commande plus urgente attend son budget pour moins de ``command_hold_seconds``, aucun
  travail moins urgent n'est lancé entre-temps.
- Pas de privation indéfinie : un travail de réconciliation, de collecte ou de fond qui attend depuis plus que sa
  borne (``starvation_seconds``) passe devant les commandes qui augmentent le risque et ignore leur garde ; il ne
  passe jamais devant une commande qui réduit le risque.
- Blocage des entrées (``block_entries``, anomalie) : les commandes qui augmentent le risque sont refusées avant
  d'être lancées (``EntriesBlockedError``, rien n'est transmis) ; celles qui le réduisent passent toujours. Les
  protections installées au serveur (stops) ne dépendent pas de l'ordonnanceur.
- Aucun travail n'est interrompu une fois lancé. À la fermeture, les travaux jamais lancés sont annulés
  (``SchedulerClosedError``) : pour eux, l'absence de transmission est certaine.
"""

from __future__ import annotations

import itertools
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import Future
from dataclasses import dataclass, field
from decimal import Decimal
from enum import IntEnum, StrEnum
from typing import Any, Final

from traderia.core.contracts.enums import RequestCategory, Side
from traderia.core.ports import BrokerDisconnectedError, BrokerPosition, BrokerRequest, TradeAction

from .rate_limit import RateLimiter

DEFAULT_COMMAND_HOLD_SECONDS: Final = 2.0
_IDLE_WAIT_SECONDS: Final = 1.0


class CallPriority(IntEnum):
    COMMAND = 0  # order_check, order_send et les lectures qu'une commande exige
    RECONCILIATION = 1  # retrouver l'effet d'une issue inconnue, revérifier après reconnexion
    COLLECTION = 2  # ticks, barres, transactions
    BACKGROUND = 3  # catalogue, découverte, travaux lourds


class CommandKind(StrEnum):
    RISK_REDUCING = "RISK_REDUCING"  # fermeture, annulation, stop posé ou resserré
    RISK_INCREASING = "RISK_INCREASING"  # entrée, ordre en attente, tout cas douteux


DEFAULT_STARVATION_SECONDS: Final[Mapping[CallPriority, float]] = {
    CallPriority.RECONCILIATION: 5.0,
    CallPriority.COLLECTION: 30.0,
    CallPriority.BACKGROUND: 120.0,
}
_RANKS: Final = {CallPriority.RECONCILIATION: 1, CallPriority.COLLECTION: 3, CallPriority.BACKGROUND: 4}
_STARVING_RANK: Final = 0.5  # après les commandes qui réduisent le risque, avant tout le reste


class SchedulerClosedError(BrokerDisconnectedError):
    """Travail annulé avant d'être lancé (ordonnanceur fermé) : rien n'a été transmis, et c'est certain."""


class EntriesBlockedError(BrokerDisconnectedError):
    """Commande qui augmente le risque refusée avant d'être lancée (entrées bloquées) : rien n'a été transmis."""


def classify_request(request: BrokerRequest, position: BrokerPosition | None = None) -> CommandKind:
    """Effet d'une demande sur le risque. Dans le doute : ``RISK_INCREASING`` (la plus restreinte).

    Un stop ne réduit le risque que s'il est posé là où il n'y en avait pas, ou resserré (plus haut pour un achat,
    plus bas pour une vente) ; retirer ou élargir un stop l'augmente (et le Risk Engine le refuse de toute façon)."""
    if request.action is TradeAction.REMOVE:
        return CommandKind.RISK_REDUCING
    if request.action is TradeAction.DEAL and request.position_ticket is not None:
        return CommandKind.RISK_REDUCING
    if request.action is TradeAction.SLTP and position is not None and position.ticket == request.position_ticket:
        new, old = request.stop_loss, position.stop_loss
        if new is not None and (old is None or _tighter(position.side, new, old)):
            return CommandKind.RISK_REDUCING
    return CommandKind.RISK_INCREASING


def _tighter(side: Side, new: Decimal, old: Decimal) -> bool:
    return new > old if side is Side.BUY else new < old


@dataclass
class _Job:
    priority: CallPriority
    kind: CommandKind | None
    seq: int
    submitted: float
    category: RequestCategory = field(compare=False)
    symbol: str | None = field(compare=False)
    fn: Callable[[], Any] = field(compare=False)
    future: Future[Any] = field(compare=False)
    for_exit: bool = field(default=False, compare=False)

    @property
    def rank(self) -> int:
        if self.priority is CallPriority.COMMAND:
            return 0 if self.kind is CommandKind.RISK_REDUCING else 2
        return _RANKS[self.priority]


class PriorityCallScheduler:
    """File à priorités, sans fil propre : ``serve`` tourne dans le fil d'appel du connecteur."""

    def __init__(
        self,
        limiter: RateLimiter,
        *,
        command_hold_seconds: float = DEFAULT_COMMAND_HOLD_SECONDS,
        starvation_seconds: Mapping[CallPriority, float] = DEFAULT_STARVATION_SECONDS,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self._limiter = limiter
        self._hold = command_hold_seconds
        self._starvation = dict(starvation_seconds)
        self._monotonic = monotonic
        self._jobs: list[_Job] = []
        self._seq = itertools.count()
        self._cv = threading.Condition()
        self._closed = False
        self._entries_blocked: str | None = None

    # ------------------------------------------------------------------------------------------ soumission

    def submit[T](
        self,
        priority: CallPriority,
        category: RequestCategory,
        fn: Callable[[], T],
        *,
        symbol: str | None = None,
        command_kind: CommandKind | None = None,
        for_exit: bool = False,
    ) -> Future[T]:
        """``for_exit`` : la commande est une sortie au sens de ``rate_limit.is_exit_request`` (D4), calculé par le
        contrôle sur la demande signée ; son attente se compte alors dans la réserve des sorties. Seule une commande
        qui réduit le risque peut le dire ; un stop resserré la réduit sans être une sortie (part ordinaire)."""
        if (priority is CallPriority.COMMAND) != (command_kind is not None):
            raise ValueError("une commande déclare son effet sur le risque ; un autre travail, non")
        if for_exit and command_kind is not CommandKind.RISK_REDUCING:
            raise ValueError("seule une commande qui réduit le risque peut être une sortie")
        future: Future[T] = Future()
        with self._cv:
            if self._closed:
                future.set_exception(SchedulerClosedError("ordonnanceur fermé : travail non lancé"))
                return future
            if command_kind is CommandKind.RISK_INCREASING and self._entries_blocked is not None:
                future.set_exception(EntriesBlockedError(f"entrées bloquées ({self._entries_blocked})"))
                return future
            job = _Job(
                priority, command_kind, next(self._seq), self._monotonic(), category, symbol, fn, future, for_exit
            )
            self._jobs.append(job)
            self._cv.notify_all()
        return future

    @property
    def pending(self) -> int:
        with self._cv:
            return len(self._jobs)

    # -------------------------------------------------------------------------------------------- blocages

    def block_entries(self, reason: str) -> None:
        """Refuse les commandes qui augmentent le risque, en attente ou à venir ; les autres continuent."""
        with self._cv:
            self._entries_blocked = reason
            refused = [j for j in self._jobs if j.kind is CommandKind.RISK_INCREASING]
            self._jobs = [j for j in self._jobs if j.kind is not CommandKind.RISK_INCREASING]
        for job in refused:
            if job.future.set_running_or_notify_cancel():
                job.future.set_exception(EntriesBlockedError(f"entrées bloquées ({reason})"))

    def unblock_entries(self) -> None:
        with self._cv:
            self._entries_blocked = None

    @property
    def entries_blocked(self) -> str | None:
        return self._entries_blocked

    # -------------------------------------------------------------------------------------------- sélection

    def _order(self, now: float) -> list[tuple[float, int, _Job]]:
        keyed: list[tuple[float, int, _Job]] = []
        for job in self._jobs:
            bound = self._starvation.get(job.priority)
            starving = bound is not None and now - job.submitted >= bound
            keyed.append((_STARVING_RANK if starving else float(job.rank), job.seq, job))
        keyed.sort(key=lambda item: (item[0], item[1]))
        return keyed

    def _select(self) -> tuple[_Job | None, float]:
        """Travail à lancer maintenant, sinon durée d'attente avant le prochain budget disponible."""
        self._jobs = [job for job in self._jobs if not job.future.cancelled()]
        shortest = _IDLE_WAIT_SECONDS
        held_rank: float | None = None
        for rank, _, job in self._order(self._monotonic()):
            if held_rank is not None and rank > held_rank:
                break  # une commande plus urgente est imminente : rien de moins urgent ne passe
            wait = self._limiter.wait_seconds(job.category, job.symbol, for_exit=job.for_exit)
            if wait <= 0.0:
                return job, 0.0
            shortest = min(shortest, wait)
            if held_rank is None and job.priority is CallPriority.COMMAND and wait <= self._hold:
                # Une commande qui augmente le risque ne retient pas un travail affamé.
                held_rank = 0.0 if job.kind is CommandKind.RISK_REDUCING else _STARVING_RANK
        return None, shortest

    # ------------------------------------------------------------------------------------------ exécution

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
