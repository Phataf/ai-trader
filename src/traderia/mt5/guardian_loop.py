"""Boucle du gardien côté Python (jalon 1.8.2) : battement de cœur toutes les 5 s, puis accord des verrous.

Le battement passe d'abord : un journal lent ne doit pas le retarder au point que le gardien croie le connecteur mort.
Un état inconnu est publié ``PAUSE_ENTRIES``, jamais ``NONE``. Les échecs attendus sont rendus à l'appelant, qui
alerte ; une exception imprévue arrête la boucle, le battement vieillit et le gardien le signale : échec fermé.

Cette boucle n'envoie aucun ordre et n'ouvre aucune session. Le processus qui la porte (connecteur ou contrôle) sera
fixé avec les services du jalon 1.10.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime, timedelta
from typing import Final, Protocol

import structlog

from traderia.control.kill_switch import JOURNAL_ERRORS
from traderia.core.contracts import KillSwitchState, LockSeen
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.core.ports import Clock
from traderia.mt5.guardian_bridge import (
    ConnectorState,
    GuardianFileError,
    HeartbeatWriter,
    LockStamp,
    lock_namer,
)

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
        lock_seen: Callable[[str], LockSeen | None] | None = None,
    ) -> None:
        self._switch = switch
        self._writers = dict(writers)
        self._connector_state = connector_state
        self._clock = clock
        self._lock_seen = lock_seen  # le verrou en place que le journal connaît ; absent : aucun n'est nommé (ADR 0051)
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
                seen = self._named(account)
            except GuardianFileError as error:
                failures.append(f"{account} : {error}")
                seen = None  # le battement part quand même : un verrou non nommé reste tenu, c'est le sens sûr
            except JOURNAL_ERRORS as error:  # le battement part ; le texte de l'erreur reste hors des relevés
                failures.append(f"{account} : journal de l'arrêt d'urgence illisible ({type(error).__name__})")
                seen = None
            try:
                writer.beat(connector_state(account), level, seen)
            except GuardianFileError as error:
                failures.append(f"{account} : {error}")
        return tuple(failures)

    def _named(self, account: str) -> LockSeen | None:
        return None if self._lock_seen is None else self._lock_seen(account)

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


class StampedSwitch(KillSwitchView, Protocol):
    """Arrêt d'urgence qui rend les verrous qu'il a gardés au journal, avec leurs textes tels que lus sur le disque."""

    @property
    def lock_stamps(self) -> Callable[[str], Iterable[LockStamp]]: ...


def named_guardian_loop(
    *,
    switch: StampedSwitch,
    writers: Mapping[str, HeartbeatWriter],
    connector_state: Callable[[str], ConnectorState],
    clock: Clock,
) -> GuardianLoop:
    """La boucle d'un service : le verrou reconnu vient toujours du journal de l'arrêt d'urgence (ADR 0051). Sans ce
    fournisseur, le gardien ne reconnaît aucun verrou et ne lâche jamais le sien."""
    return GuardianLoop(
        switch=switch,
        writers=writers,
        connector_state=connector_state,
        clock=clock,
        lock_seen=lock_namer({account: writer.files for account, writer in writers.items()}, switch.lock_stamps),
    )
