"""Service du connecteur (préparation, ADR 0003) : un processus, un terminal, un compte, un fil d'appel.

Assemble l'adaptateur, la supervision de session et l'ordonnanceur à priorités :

- le fil d'appel se réserve le terminal (``bind_call_thread``) puis sert l'ordonnanceur ;
- avant chaque travail, la session est vérifiée sans dormir (``SessionSupervisor.attempt``) : session indisponible =
  ``ReconnectPendingError``, rien n'est transmis ;
- au démarrage, la provenance du port est confrontée au type d'environnement de la base (``EnvironmentGuard``,
  ADR 0034 § 3) : la garde réelle viendra avec la migration ``0003`` de la coordination ; sans garde, pas de service ;
- une lecture rend ses données ET leur attestation (``SessionProvenance``) : session inchangée pendant la lecture,
  compte relu et conforme. Une lecture non attestée n'est jamais enregistrée comme observation XM ;
- une commande est refusée tant qu'une réconciliation est due (démarrage, reconnexion) : rien n'est transmis.

La persistance, le Broker Compliance Engine et les traductions vers les contrats v2 viendront avec les jalons
suivants ; ce module n'en dépend pas.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from concurrent.futures import Future
from typing import Final, Protocol

from traderia.core.contracts.enums import DataOrigin, RequestCategory
from traderia.core.ports import BrokerDisconnectedError

from .adapter import Mt5Broker, SessionProvenance
from .scheduler import CallPriority, PriorityCallScheduler
from .session import ReconnectPendingError, SessionState, SessionSupervisor

STOP_TIMEOUT_SECONDS: Final = 30.0


class EnvironmentGuard(Protocol):
    """Refuse (lève) une provenance de port incompatible avec le type de la base (ADR 0034 § 3)."""

    def __call__(self, origin: DataOrigin) -> None: ...


class ReconciliationRequiredError(BrokerDisconnectedError):
    """Commande refusée : réconciliation due (démarrage ou reconnexion). Rien n'a été transmis, et c'est certain."""


class ConnectorService:
    def __init__(
        self,
        broker: Mt5Broker,
        supervisor: SessionSupervisor,
        scheduler: PriorityCallScheduler,
        environment_guard: EnvironmentGuard,
    ) -> None:
        self._broker = broker
        self._supervisor = supervisor
        self._scheduler = scheduler
        self._guard = environment_guard
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --------------------------------------------------------------------------------------- cycle de vie

    def start(self, *, connect_timeout_seconds: float) -> None:
        """Lance le fil d'appel, ouvre la session, puis confronte la provenance au type de la base."""
        if self._thread is not None:
            raise RuntimeError("service déjà démarré")
        self._thread = threading.Thread(target=self._serve, name="mt5-call-thread", daemon=True)
        self._thread.start()
        connected = self._scheduler.submit(
            CallPriority.RECONCILIATION,
            RequestCategory.INFO,
            lambda: self._supervisor.ensure_connected(max_wait_seconds=connect_timeout_seconds),
        )
        try:
            connected.result()
            origin = self._scheduler.submit(
                CallPriority.RECONCILIATION, RequestCategory.INFO, lambda: self._broker.data_origin
            ).result()
            self._guard(origin)
        except BaseException:
            self.stop()
            raise

    def _serve(self) -> None:
        self._broker.bind_call_thread()
        self._scheduler.serve(self._stop)

    def stop(self) -> None:
        """Ferme la session dans le fil d'appel, puis arrête l'ordonnanceur (travaux en attente : non transmis)."""
        if self._thread is None:
            return
        if self._thread.is_alive():
            closing = self._scheduler.submit(CallPriority.COMMAND, RequestCategory.INFO, self._close_session)
            closing.exception(timeout=STOP_TIMEOUT_SECONDS)
        self._stop.set()
        self._scheduler.close()
        self._thread.join(timeout=STOP_TIMEOUT_SECONDS)
        self._thread = None

    def _close_session(self) -> None:
        if self._broker.session_open:
            self._broker.disconnect()

    # --------------------------------------------------------------------------------------------- travaux

    def _ready(self) -> None:
        if self._supervisor.attempt() is not SessionState.CONNECTED:
            raise ReconnectPendingError(self._supervisor.state)

    def read[T](
        self,
        priority: CallPriority,
        category: RequestCategory,
        fn: Callable[[Mt5Broker], T],
        *,
        symbol: str | None = None,
    ) -> Future[tuple[T, SessionProvenance]]:
        """Lecture attestée : rend les données et la preuve qu'elles viennent d'une seule session vérifiée."""
        if priority is CallPriority.COMMAND:
            raise ValueError("une lecture n'est pas une commande")

        def job() -> tuple[T, SessionProvenance]:
            self._ready()
            epoch = self._broker.session_epoch
            result = fn(self._broker)
            return result, self._broker.attest(epoch)

        return self._scheduler.submit(priority, category, job, symbol=symbol)

    def command[T](self, category: RequestCategory, fn: Callable[[Mt5Broker], T]) -> Future[T]:
        """Travail de commande (``check``, ``send``) : refusé tant qu'une réconciliation est due."""

        def job() -> T:
            self._ready()
            if self._supervisor.reconciliation_required:
                raise ReconciliationRequiredError("réconciliation due avant toute commande : rien n'a été transmis")
            return fn(self._broker)

        return self._scheduler.submit(CallPriority.COMMAND, category, job)

    def reconciliation[T](self, fn: Callable[[Mt5Broker], T]) -> Future[T]:
        """Travail de réconciliation (priorité juste sous les commandes) ; la levée de l'exigence reste explicite."""

        def job() -> T:
            self._ready()
            return fn(self._broker)

        return self._scheduler.submit(CallPriority.RECONCILIATION, RequestCategory.HISTORY, job)

    def acknowledge_reconciliation(self) -> Future[None]:
        return self._scheduler.submit(
            CallPriority.RECONCILIATION, RequestCategory.INFO, self._supervisor.acknowledge_reconciliation
        )
