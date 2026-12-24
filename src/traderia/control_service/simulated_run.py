"""Une session **simulée** en cours : ses passages, l'arrêt demandé et sa fin.

L'arrêt demandé vient d'une personne ; aucune échéance ne le demande. Dès le passage suivant : plus aucune entrée,
chaque position inscrite au carnet des sorties, demande écrite au journal. La boucle continue ensuite de tourner, au
plus la durée réglée, et chaque fermeture suit le chemin de toutes les autres.

- **Tout est fermé et réglé** : fin ordinaire, ou sur limite si une règle du registre refuse encore une entrée.
- **Il reste quelque chose, ou une lecture manque, à la fin du délai** : fin non constatée.
- **Demande d'arrêt impossible à écrire** : les sorties partent quand même, mais la fin n'est jamais ordinaire.
- **Défaut de la boucle** : fin non constatée, avec ce qui reste.
- **Verrou de la base perdu** : plus rien ne tourne, rien n'est écrit. Un autre processus tient peut-être la base ; le
  démarrage suivant constatera la fin.

``SessionState`` est ce qu'un écran montre : la phase, la demande, son échéance, ce qui reste et la fin.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final, Protocol

from traderia.control_service.loop import PassHealth, PassReport
from traderia.control_service.simulated_limits import read_touched
from traderia.control_service.simulated_session import EndKind, SessionEnd, end_of_session
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

MIN_STOP_WAIT: Final = timedelta(seconds=30)
MAX_STOP_WAIT: Final = timedelta(seconds=3600)

_log = get_logger(__name__)


class Phase(StrEnum):
    RUNNING = "RUNNING"
    STOPPING = "STOPPING"
    ENDED = "ENDED"
    LOCK_LOST = "LOCK_LOST"


@dataclass(frozen=True, slots=True, kw_only=True)
class Remaining:
    """Ce qui reste du compte. ``None`` : illisible, donc jamais « rien »."""

    ledger_seq: int | None
    open_positions: int | None
    resting_orders: int | None
    unsettled_commands: int | None

    @property
    def nothing(self) -> bool:
        left = (self.open_positions, self.resting_orders, self.unsettled_commands)
        return self.ledger_seq is not None and left == (0, 0, 0)


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionState:
    phase: Phase
    stop_requested_at: datetime | None = None
    deadline_at: datetime | None = None
    closing: tuple[int, ...] = ()  # positions ouvertes à la demande
    left: Remaining | None = None  # ``None`` avant toute demande
    end: SessionEnd | None = None


class LoopPort(Protocol):
    def request_stop(self) -> None: ...

    def run_once(self) -> PassReport: ...


class RunPort(Protocol):
    def holds_lock(self) -> bool:
        """``False`` dès que le verrou est perdu ou douteux, et pour toujours."""
        ...

    def close_everything(self) -> tuple[int, ...]:
        """Désormais, chaque passage inscrit au carnet toute position du programme. Rend les tickets ouverts à cet
        instant. N'envoie rien, et n'annule aucun ordre en attente : aucun n'est accepté dans une session simulée."""
        ...

    def record_stop_requested(self, positions: tuple[int, ...]) -> None: ...

    def remaining(self) -> Remaining: ...

    def register_limits(self) -> tuple[str, ...] | None:
        """Règles du registre qui refusent une entrée ; ``None`` : illisibles."""
        ...

    def limits_touched(self) -> tuple[str, ...]:
        """Règles du registre qui ont refusé une entrée pendant la session, lues dans la base. Toute panne lève."""
        ...

    def record_end(self, finished: SessionEnd) -> None: ...


class SimulatedSession:
    def __init__(self, loop: LoopPort, port: RunPort, *, account_ref: str, stop_wait: timedelta, clock: Clock) -> None:
        if not MIN_STOP_WAIT <= stop_wait <= MAX_STOP_WAIT:
            raise ValueError("durée d'attente à l'arrêt hors de ses bornes : de 30 à 3600 secondes")
        self._loop = loop
        self._port = port
        self._ref = account_ref
        self._wait = stop_wait
        self._clock = clock
        self._asked = threading.Event()
        self._stop_recorded = False
        self._state = SessionState(phase=Phase.RUNNING)

    def request_stop(self) -> None:
        """Appelable d'un autre fil ; le passage suivant agit. Une demande répétée ne change rien."""
        self._asked.set()

    def step(self) -> SessionState:
        """Un passage. Après la fin ou la perte du verrou, rien ne tourne plus."""
        if self._state.phase in {Phase.ENDED, Phase.LOCK_LOST}:
            return self._state
        if not self._port.holds_lock():
            _log.critical("simulated_session.lock_lost", account_ref=self._ref)
            self._state = replace(self._state, phase=Phase.LOCK_LOST)
            return self._state
        if self._asked.is_set() and self._state.phase is Phase.RUNNING:
            self._begin_stop()
        report = self._loop.run_once()
        if report.health is PassHealth.STOPPED:
            limits = self._port.register_limits()
            return self._finish(self._port.remaining(), limits, constated=False, whole=False)
        if self._state.phase is Phase.STOPPING:
            return self._towards_the_end()
        return self._state

    def _begin_stop(self) -> None:
        self._loop.request_stop()
        now, closing = self._clock.now(), self._port.close_everything()
        self._state = SessionState(
            phase=Phase.STOPPING, stop_requested_at=now, deadline_at=now + self._wait, closing=closing
        )
        try:
            self._port.record_stop_requested(closing)
            self._stop_recorded = True
        except Exception as error:  # les sorties n'attendent pas le journal ; la fin ne sera pas ordinaire
            _log.critical("simulated_session.stop_not_recorded", account_ref=self._ref, error_type=type(error).__name__)

    def _towards_the_end(self) -> SessionState:
        left, limits = self._port.remaining(), self._port.register_limits()
        if left.nothing and limits is not None:
            return self._finish(left, limits, constated=self._stop_recorded)
        deadline = self._state.deadline_at
        if deadline is not None and self._clock.now() >= deadline:
            return self._finish(left, limits, constated=False)
        self._state = replace(self._state, left=left)
        return self._state

    def _finish(
        self, left: Remaining, limits: tuple[str, ...] | None, *, constated: bool, whole: bool = True
    ) -> SessionState:
        """``whole`` : le dernier passage est allé au bout. Sinon, les limites touchées sont inconnues."""
        finished = end_of_session(
            at=self._clock.now(),
            limits=limits or (),
            limits_touched=read_touched(self._port.limits_touched, self._ref) if whole else None,
            ledger_seq=left.ledger_seq,
            open_positions=left.open_positions,
            resting_orders=left.resting_orders,
            unsettled_commands=left.unsettled_commands,
        )
        if not constated or limits is None:
            finished = replace(finished, kind=EndKind.NOT_CONSTATED)
        self._port.record_end(finished)
        self._state = replace(self._state, phase=Phase.ENDED, left=left, end=finished)
        return self._state


__all__ = [
    "MAX_STOP_WAIT",
    "MIN_STOP_WAIT",
    "LoopPort",
    "Phase",
    "Remaining",
    "RunPort",
    "SessionState",
    "SimulatedSession",
]
