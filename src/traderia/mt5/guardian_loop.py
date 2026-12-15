"""Boucle du gardien côté Python (jalon 1.8.2) : battement de cœur toutes les 5 s, puis accord des verrous.

Le battement passe d'abord : un journal lent ne doit pas le retarder au point que le gardien croie le connecteur mort.
Un état inconnu est publié ``PAUSE_ENTRIES``, jamais ``NONE``. Les échecs attendus sont rendus à l'appelant, qui
alerte ; une exception imprévue arrête la boucle, le battement vieillit et le gardien le signale : échec fermé.

Cette boucle n'envoie aucun ordre et n'ouvre aucune session. Le processus qui la porte (connecteur ou contrôle) sera
fixé avec les services du jalon 1.10.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Final, Protocol

import structlog

from traderia.core.contracts import KillSwitchState
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.core.ports import Clock
from traderia.mt5.guardian_bridge import ConnectorState, GuardianFileError, HeartbeatWriter

BEAT_PERIOD: Final = timedelta(seconds=5)

_log = structlog.get_logger(__name__)


class KillSwitchView(Protocol):
    def state(self, account_ref: str) -> KillSwitchState | None: ...

    def sync(self) -> tuple[str, ...]: ...


class GuardianLoop:
    def __init__(
        self,
        *,
        switch: KillSwitchView,
        writers: Mapping[str, HeartbeatWriter],
        connector_state: Callable[[str], ConnectorState],
        clock: Clock,
    ) -> None:
        self._switch = switch
        self._writers = dict(writers)
        self._connector_state = connector_state
        self._clock = clock
        self._last: datetime | None = None

    def tick(self) -> tuple[str, ...]:
        """À appeler au moins chaque seconde ; agit quand un battement est dû. Rend ce qui a échoué."""
        now = self._clock.now()
        # une horloge qui recule rend un battement dû au lieu de le suspendre
        if self._last is not None and timedelta(0) <= now - self._last < BEAT_PERIOD:
            return ()
        self._last = now
        return (*self._beat(self._connector_state), *self._switch.sync())

    def _beat(self, connector_state: Callable[[str], ConnectorState]) -> tuple[str, ...]:
        failures: list[str] = []
        for account, writer in self._writers.items():
            state = self._switch.state(account)
            level = KillSwitchLevel.PAUSE_ENTRIES if state is None else state.level
            try:
                writer.beat(connector_state(account), level)
            except GuardianFileError as error:
                failures.append(f"{account} : {error}")
        return tuple(failures)

    def run(
        self, stop: threading.Event, *, on_failure: Callable[[tuple[str, ...]], None], period_seconds: float = 1.0
    ) -> None:
        while not stop.is_set():
            failures = self.tick()
            if failures:
                _log.error("guardian_loop_failures", failures=len(failures))
                on_failure(failures)
            stop.wait(period_seconds)
        failures = self._beat(lambda _account: "STOPPING")
        if failures:
            on_failure(failures)
