"""Le service XM en développement : démarrer, faire marcher la boucle, s'arrêter (ADR 0058, § 7 et 10).

- **Démarrer** : ``start`` prend tout dans l'ordre, puis assemble. Au premier refus, tout est rendu.
- **Marcher** : le fil qui appelle ``run`` porte la boucle, et lui seul parle au courtier. Un fil porte le signe de
  vie, un autre la lecture des alertes ; aucun des deux ne retient le programme.
- **S'arrêter** : la boucle finit seule, quand le compte est à plat ou que chaque position laissée est nommée. Le signe
  de vie cesse **avant** que le bail soit rendu ; puis tout est rendu, de la dernière prise à la première.

Trois lignes au journal, chacune avec le compte : ``starting`` avant la première étape, ``started`` avant le premier
passage, ``stopped`` quand tout est rendu. Un service relancé puis figé en se connectant se voit donc : ``starting``
est écrite, et rien ne la suit. ``started`` ne dit pas que les sorties sont surveillées.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Final, Protocol

from traderia.control.kill_switch import KillSwitch
from traderia.control_service.xm_loop import Ended, LoopView
from traderia.control_service.xm_pulse import Locks, Signs
from traderia.control_service.xm_start import GiveBack, StartStep, Taking, give_back, take_in_order
from traderia.core.ports import Clock
from traderia.mt5.guardian_bridge import HeartbeatWriter
from traderia.mt5.guardian_loop import named_guardian_loop
from traderia.observability.logging import get_logger

from .xm_assembly import AssembledXm

_log = get_logger(__name__)

PULSE_THREAD: Final = "xm-pulse"


class Loop(Protocol):
    """``XmAccountLoop``."""

    def run_once(self) -> LoopView: ...

    def request_stop(self) -> None: ...

    def allow_left_open(self, tickets: frozenset[int]) -> None: ...


class Pulse(Protocol):
    """``XmPulse``."""

    def run(self, stop: threading.Event, signs: Signs, locks: Locks) -> None: ...


class AlertsReader(Protocol):
    """``XmAlerts``."""

    def start(self) -> None: ...

    def stop(self) -> None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class Machine:
    """Ce qui marche ensemble. ``signs`` écrit le signe de vie ; ``locks`` accorde les verrous de l'arrêt d'urgence."""

    loop: Loop
    pulse: Pulse
    signs: Signs
    locks: Locks
    alerts: AlertsReader


@dataclass(frozen=True, slots=True, kw_only=True)
class Pacing:
    """Donnés par la configuration, sans valeur par défaut."""

    between_passes: timedelta
    pulse_stop_wait: timedelta  # un disque figé peut retenir le signe de vie : l'arrêt n'attend pas plus


def machine(
    assembled: AssembledXm,
    *,
    account_ref: str,
    kill_switch: KillSwitch,
    writer: HeartbeatWriter,
    alerts: AlertsReader,
    clock: Clock,
) -> Machine:
    pulse = assembled.pulse
    signs = named_guardian_loop(  # sans le nom du verrou, aucun arrêt levé ne le serait chez le gardien (ADR 0051)
        switch=kill_switch, writers={account_ref: writer}, connector_state=pulse.connector_state, clock=clock
    )
    return Machine(loop=assembled.loop, pulse=pulse, signs=signs, locks=kill_switch, alerts=alerts)


class XmService:
    """Sert une seule fois : fini, il ne repart pas."""

    def __init__(
        self,
        parts: Machine,
        *,
        account_ref: str,
        taken: Sequence[GiveBack],
        pacing: Pacing,
        sleep: Callable[[float], None],
    ) -> None:
        self._parts = parts
        self._ref = account_ref
        self._taken = tuple(taken)
        self._pacing = pacing
        self._sleep = sleep
        self._pulse_ends = threading.Event()
        self._pulse = threading.Thread(
            target=parts.pulse.run, args=(self._pulse_ends, parts.signs, parts.locks), name=PULSE_THREAD, daemon=True
        )

    # --- d'un autre fil

    def request_stop(self) -> None:
        self._parts.loop.request_stop()

    def allow_left_open(self, tickets: frozenset[int]) -> None:
        self._parts.loop.allow_left_open(tickets)

    # --- le fil de la boucle

    def run(self) -> Ended:
        """Jusqu'à la fin de la boucle. Un arrêt brutal (``KeyboardInterrupt``) rend tout aussi, puis remonte."""
        if self._pulse_ends.is_set():
            raise RuntimeError("service déjà fini")
        try:
            self._parts.alerts.start()
            _log.warning("xm_service.started", account_ref=self._ref)
            self._pulse.start()
            view, ended = self._passes()
        finally:
            self._end()
        _log.warning(
            "xm_service.stopped",
            account_ref=self._ref,
            kind=ended.kind.value,
            positions_left=None if view.left is None else len(view.left.positions),  # ``None`` : pas lues
        )
        return ended

    def _passes(self) -> tuple[LoopView, Ended]:
        while True:
            view = self._parts.loop.run_once()
            if view.ended is not None:
                return view, view.ended
            self._sleep(self._pacing.between_passes.total_seconds())

    def _end(self) -> None:
        """Rien n'empêche de rendre ce qui a été pris. Un échec remonte : ``stopped`` ne s'écrit alors pas."""
        try:
            self._pulse_ends.set()
            self._parts.alerts.stop()
            if self._pulse.ident is not None:
                self._pulse.join(self._pacing.pulse_stop_wait.total_seconds())
                if self._pulse.is_alive():
                    _log.error("xm_service.pulse_not_ended", account_ref=self._ref)
        finally:
            give_back(self._taken)


def start(
    takings: Sequence[Taking],
    build: Callable[[], Machine],
    *,
    account_ref: str,
    pacing: Pacing,
    sleep: Callable[[float], None],
) -> XmService:
    """``takings`` : dans l'ordre de l'ADR 0058, § 7. ``build`` est la dernière étape : une pièce absente rend tout."""
    built: list[Machine] = []
    last = Taking(StartStep.ASSEMBLY, lambda: built.append(build()))
    _log.warning("xm_service.starting", account_ref=account_ref)
    taken = take_in_order((*takings, last), account_ref=account_ref)
    return XmService(built[0], account_ref=account_ref, taken=taken, pacing=pacing, sleep=sleep)


__all__ = ["Machine", "Pacing", "XmService", "machine", "start"]
