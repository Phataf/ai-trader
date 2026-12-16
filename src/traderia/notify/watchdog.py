"""Chien de garde (jalon 1.9) : il observe l'état des services et notifie les transitions ; il ne redémarre rien.

- Le relevé vient d'une fonction qui rend un ``OpsHealthReport`` (en production, l'API d'exploitation sur la base en
  lecture seule) ; la notification passe par le port ``Notifier`` (journal seul par défaut, Telegram sur option).
- Le premier relevé sert de référence, sans notification ; ensuite, chaque changement d'état d'un service est notifié
  une fois (la déduplication du notificateur s'ajoute).
- Un état connu (démarrage, fonctionnement, dégradé, arrêté) est confirmé en comparant l'âge d'un battement aux
  seuils ; tant que ``clock_check`` vaut ``UNQUALIFIED`` (D3), son message porte la marque fixe « (horloge non
  qualifiée) ». Un état inconnu ne repose sur aucun âge : il n'est pas marqué.
- Aucun redémarrage, aucune action sur un processus, aucun accès au contrôle, au connecteur ni au coffre-fort : le
  redémarrage relève du gestionnaire de services Windows (chantier 6). Un test le vérifie sur l'arbre syntaxique.
- Identifiant d'instance : un uuid7 à chaque démarrage.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from traderia.core.contracts.enums import ClockCheck, ServiceState
from traderia.core.contracts.ops import OpsHealthReport
from traderia.core.ids import uuid7
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

from .delivery import DeliveryOutcome, Notifier
from .messages import state_changed

MAX_INTERVAL_SECONDS: Final = 3600.0

ReportSource = Callable[[], OpsHealthReport]
Wait = Callable[[float], bool]
"""Attend ``seconds`` ; rend ``True`` si l'arrêt est demandé (sémantique de ``threading.Event.wait``)."""


@dataclass(frozen=True, slots=True)
class Transition:
    service: str
    previous: ServiceState
    current: ServiceState
    outcome: DeliveryOutcome


@dataclass(frozen=True, slots=True)
class Tick:
    baseline: bool
    clock_check: ClockCheck
    transitions: tuple[Transition, ...]


class Watchdog:
    def __init__(
        self, source: ReportSource, notifier: Notifier, clock: Clock, *, instance_id: UUID | None = None
    ) -> None:
        self._source = source
        self._notifier = notifier
        self._clock = clock
        self.instance_id = instance_id if instance_id is not None else uuid7()
        self._last: dict[str, ServiceState] | None = None

    def tick(self) -> Tick:
        report = self._source()
        current: dict[str, ServiceState] = {h.service: h.state for h in report.services}
        log = get_logger(__name__)
        if self._last is None:
            self._last = current
            log.info("watchdog.baseline", instance_id=str(self.instance_id), clock_check=report.clock_check.value)
            return Tick(baseline=True, clock_check=report.clock_check, transitions=())
        unqualified = report.clock_check is ClockCheck.UNQUALIFIED
        transitions: list[Transition] = []
        for service, state in current.items():
            previous = self._last.get(service, ServiceState.UNKNOWN)
            if state is previous:
                continue
            notification = state_changed(
                service,
                state,
                report.generated_at_utc,
                clock_unqualified=unqualified and state is not ServiceState.UNKNOWN,
            )
            outcome = self._notifier.send(notification)
            transitions.append(Transition(service, previous, state, outcome))
            log.info(
                "watchdog.transition",
                instance_id=str(self.instance_id),
                service=service,
                previous=previous.value,
                current=state.value,
                delivery=outcome.status.value,
            )
        self._last = current
        return Tick(baseline=False, clock_check=report.clock_check, transitions=tuple(transitions))

    def run(self, *, interval_seconds: float, wait: Wait, max_ticks: int | None = None) -> int:
        """Relève, puis attend, jusqu'à l'arrêt demandé ou ``max_ticks`` relevés. Rend le nombre de relevés."""
        if not (math.isfinite(interval_seconds) and 0 < interval_seconds <= MAX_INTERVAL_SECONDS):
            raise ValueError(f"intervalle du chien de garde : de 0 exclu à {MAX_INTERVAL_SECONDS:.0f} s")
        if max_ticks is not None and max_ticks < 1:
            raise ValueError("nombre de relevés : au moins 1")
        ticks = 0
        while True:
            self.tick()
            ticks += 1
            if max_ticks is not None and ticks >= max_ticks:
                return ticks
            if wait(interval_seconds):
                return ticks


__all__ = ["MAX_INTERVAL_SECONDS", "ReportSource", "Tick", "Transition", "Wait", "Watchdog"]
