"""Service du connecteur (ADR 0003) : un processus, un terminal, un compte, un fil d'appel.

Assemble l'adaptateur, la supervision de session, l'ordonnanceur à priorités et l'autorité des reçus de provenance :

- le fil d'appel se réserve le terminal (``bind_call_thread``) puis sert l'ordonnanceur ;
- avant chaque travail, la session est vérifiée sans dormir (``SessionSupervisor.attempt``) : session indisponible =
  ``ReconnectPendingError``, rien n'est transmis ;
- au démarrage, la provenance du port est confrontée au type d'environnement de la base (``environment_refusal``,
  ADR 0034 § 3) : port XM sur base ``OPERATIONAL``, port ``SIMULATED`` sur base ``SIMULATION``, rien d'autre. Le type
  est lu par ``environment_kind`` (en base après la migration 0003 ; injecté dans les tests) ;
- chaque session vérifiée d'une source XM est ouverte dans la ``ReceiptAuthority`` (événement d'audit), et fermée dès
  qu'elle se perd : ses reçus ne valent plus rien ;
- ``read_rows`` rend les lignes traduites, l'attestation de la lecture (même session, compte relu) et, pour une source
  XM, le reçu scellé de ces lignes-là : sans reçu valide, aucune ligne XM n'est écrite ;
- les commandes passent par ``command`` : une commande qui augmente le risque est refusée tant qu'une réconciliation
  est due ou qu'une issue inconnue reste ouverte (``OutstandingBook``) ; rien n'est transmis. Une commande qui réduit
  le risque reste permise. L'ordonnanceur distingue les deux (``scheduler.py``) ;
- une issue inconnue se réconcilie (``reconcile_outstanding``) et ne sort du registre que sur un état sûr confirmé ;
  une décision humaine consignée (``resolve_outstanding``) lève son blocage sans l'en sortir, et le journal garde
  l'issue inconnue (C11) ; jamais de renvoi. La levée de l'exigence de réconciliation (``acknowledge_reconciliation``)
  est refusée tant qu'une entrée du registre bloque. Les entrées restent refusées par le Risk Engine tant qu'aucune
  preuve du courtier ne donne d'issue certaine (``ENTRY_UNSETTLED``).

Aucun service opérationnel de collecte ou de qualification n'est activé avant que la migration 0003, la lecture du
type de base et la vérification des reçus à l'écriture ne soient en place (décision du propriétaire, 2026-12-07).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Sequence
from concurrent.futures import Future
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from traderia.control.keys import HmacKeyRing
from traderia.core.contracts.enums import XM_ORIGINS, RequestCategory
from traderia.core.contracts.orders import ManagementCommand, OrderCommand
from traderia.core.ports import BrokerDisconnectedError, Clock
from traderia.core.provenance import (
    EnvironmentKind,
    ProvenanceError,
    ProvenanceReceipt,
    ReceiptAuthority,
    ReceiptedRow,
    VerifiedSession,
    environment_refusal,
)

from .adapter import Mt5Broker, SessionProvenance
from .reconcile import OutstandingBook, OwnerResolution, ReconcileQuery, ReconcileResult, reconcile
from .scheduler import CallPriority, CommandKind, PriorityCallScheduler
from .session import ReconnectPendingError, SessionState, SessionSupervisor

STOP_TIMEOUT_SECONDS: Final = 30.0


class EnvironmentRefusedError(ProvenanceError):
    """La provenance du port est incompatible avec le type de la base : le service ne démarre pas."""


class ReconciliationRequiredError(BrokerDisconnectedError):
    """Commande refusée : réconciliation due (démarrage, reconnexion) ou issue inconnue ouverte. Rien n'a été transmis,
    et c'est certain : le refus précède tout appel au terminal."""


class ReconciliationBlockedError(RuntimeError):
    """Levée de l'exigence de réconciliation refusée : des issues inconnues restent ouvertes."""


@dataclass(frozen=True, slots=True)
class AttestedRows[R: ReceiptedRow]:
    rows: tuple[R, ...]
    provenance: SessionProvenance
    receipt: ProvenanceReceipt | None  # None : source simulée (aucun reçu exigé)


class ConnectorService:
    def __init__(
        self,
        broker: Mt5Broker,
        supervisor: SessionSupervisor,
        scheduler: PriorityCallScheduler,
        *,
        environment_kind: Callable[[], EnvironmentKind],
        receipts: ReceiptAuthority,
        outstanding: OutstandingBook,
        clock: Clock,
    ) -> None:
        self._broker = broker
        self._supervisor = supervisor
        self._scheduler = scheduler
        self._environment_kind = environment_kind
        self._receipts = receipts
        self._outstanding = outstanding
        self._clock = clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --------------------------------------------------------------------------------------- cycle de vie

    def start(self, *, connect_timeout_seconds: float) -> None:
        """Lance le fil d'appel, ouvre la session, puis confronte la provenance au type de la base."""
        if self._thread is not None:
            raise RuntimeError("service déjà démarré")
        self._thread = threading.Thread(target=self._serve, name="mt5-call-thread", daemon=True)
        self._thread.start()
        try:
            self._submit(
                CallPriority.RECONCILIATION, RequestCategory.INFO, lambda: self._open(connect_timeout_seconds)
            ).result()
        except BaseException:
            self.stop()
            raise

    def _open(self, connect_timeout_seconds: float) -> None:
        self._supervisor.ensure_connected(max_wait_seconds=connect_timeout_seconds)
        refusal = environment_refusal(self._broker.data_origin, self._environment_kind())
        if refusal is not None:
            raise EnvironmentRefusedError(refusal)
        self._sync_receipts()

    def _serve(self) -> None:
        self._broker.bind_call_thread()
        self._scheduler.serve(self._stop)

    def stop(self) -> None:
        """Ferme la session dans le fil d'appel, puis arrête l'ordonnanceur (travaux en attente : non transmis)."""
        if self._thread is None:
            return
        if self._thread.is_alive():
            closing = self._submit(CallPriority.RECONCILIATION, RequestCategory.INFO, self._close_session)
            closing.exception(timeout=STOP_TIMEOUT_SECONDS)
        self._stop.set()
        self._scheduler.close()
        self._thread.join(timeout=STOP_TIMEOUT_SECONDS)
        self._thread = None

    def _close_session(self) -> None:
        self._receipts.close_session()
        if self._broker.session_open:
            self._broker.disconnect()

    # --------------------------------------------------------------------------------------------- sessions

    def _sync_receipts(self) -> None:
        """Aligne l'autorité des reçus sur la session de l'adaptateur (ouverte, renouvelée ou perdue)."""
        broker = self._broker
        live = broker.session_open and broker.verified
        if not live:
            if self._receipts.current_epoch is not None:
                self._receipts.close_session()
            return
        if broker.data_origin not in XM_ORIGINS or self._receipts.current_epoch == broker.session_epoch:
            return
        self._receipts.close_session()
        self._receipts.open_session(
            VerifiedSession(
                data_origin=broker.data_origin,
                account_ref=broker.account_ref,
                session_epoch=broker.session_epoch,
                terminal_build=broker.terminal_build,
                module_version=broker.module_version,
            )
        )

    def _ready(self) -> None:
        state = self._supervisor.attempt()
        self._sync_receipts()
        if state is not SessionState.CONNECTED:
            raise ReconnectPendingError(self._supervisor.state)

    def _submit[T](
        self,
        priority: CallPriority,
        category: RequestCategory,
        fn: Callable[[], T],
        *,
        symbol: str | None = None,
        command_kind: CommandKind | None = None,
        for_exit: bool = False,
    ) -> Future[T]:
        def job() -> T:
            try:
                return fn()
            finally:
                self._sync_receipts()  # une session perdue pendant le travail ferme aussitôt ses reçus

        return self._scheduler.submit(
            priority, category, job, symbol=symbol, command_kind=command_kind, for_exit=for_exit
        )

    # --------------------------------------------------------------------------------------------- travaux

    def read[T](
        self,
        priority: CallPriority,
        category: RequestCategory,
        fn: Callable[[Mt5Broker], T],
        *,
        symbol: str | None = None,
    ) -> Future[tuple[T, SessionProvenance]]:
        """Lecture attestée (même session, compte relu), sans reçu : pour ce qui n'est pas écrit comme ligne XM."""
        if priority is CallPriority.COMMAND:
            raise ValueError("une lecture n'est pas une commande")

        def job() -> tuple[T, SessionProvenance]:
            self._ready()
            epoch = self._broker.session_epoch
            result = fn(self._broker)
            return result, self._broker.attest(epoch)

        return self._submit(priority, category, job, symbol=symbol)

    def read_rows[R: ReceiptedRow](
        self,
        priority: CallPriority,
        category: RequestCategory,
        operation: str,
        fn: Callable[[Mt5Broker], Sequence[R]],
        *,
        symbol: str | None = None,
    ) -> Future[AttestedRows[R]]:
        """Lecture puis traduction en lignes de contrat (``fn``) ; pour une source XM, reçu scellé de ces lignes."""
        if priority is CallPriority.COMMAND:
            raise ValueError("une lecture n'est pas une commande")

        def job() -> AttestedRows[R]:
            self._ready()
            epoch = self._broker.session_epoch
            started = self._clock.now()
            rows = tuple(fn(self._broker))
            proof = self._broker.attest(epoch)
            receipt = None
            if proof.data_origin in XM_ORIGINS and rows:  # lecture vide : rien à attester ni à écrire
                receipt = self._receipts.issue(
                    session_epoch=epoch, operation=operation, read_started_at=started, rows=rows
                )
            return AttestedRows(rows=rows, provenance=proof, receipt=receipt)

        return self._submit(priority, category, job, symbol=symbol)

    def command[T](
        self, category: RequestCategory, kind: CommandKind, fn: Callable[[Mt5Broker], T], *, for_exit: bool = False
    ) -> Future[T]:
        """Travail de commande (``check``, ``send``). Tant qu'une réconciliation est due, une commande qui augmente le
        risque est refusée (rien n'est transmis) ; une commande qui le réduit (fermeture, annulation, stop resserré)
        reste permise : une anomalie ne désactive jamais la réduction sûre du risque. ``for_exit`` : sortie au sens de
        ``rate_limit.is_exit_request`` sur la demande signée (réserve des sorties, D4) ; ``fn`` passe alors la
        position relue à ``prepare_send(..., closing=...)``."""

        def job() -> T:
            self._ready()
            if kind is CommandKind.RISK_INCREASING:
                if self._supervisor.reconciliation_required:
                    raise ReconciliationRequiredError("réconciliation due avant toute entrée : rien n'a été transmis")
                if self._outstanding.blocking:
                    raise ReconciliationRequiredError(
                        "issue inconnue non résolue : aucune entrée, rien n'a été transmis"
                    )
            return fn(self._broker)

        return self._submit(CallPriority.COMMAND, category, job, command_kind=kind, for_exit=for_exit)

    def reconciliation[T](self, fn: Callable[[Mt5Broker], T]) -> Future[T]:
        """Travail de réconciliation (juste sous les commandes) ; la levée de l'exigence reste explicite."""

        def job() -> T:
            self._ready()
            return fn(self._broker)

        return self._submit(CallPriority.RECONCILIATION, RequestCategory.HISTORY, job)

    def acknowledge_reconciliation(self) -> Future[None]:
        """Lève l'exigence de réconciliation (positions et ordres relus) ; refusé tant qu'une issue reste inconnue."""

        def job() -> None:
            if self._outstanding.blocking:
                raise ReconciliationBlockedError("issues inconnues ouvertes : résoudre avant de reprendre les entrées")
            self._supervisor.acknowledge_reconciliation()

        return self._submit(CallPriority.RECONCILIATION, RequestCategory.INFO, job)

    def open_outstanding(self, command_id: UUID, query: ReconcileQuery, *, stop_move_of: int | None) -> Future[None]:
        """Une commande a reçu une issue inconnue : elle entre au registre (appelé par la passerelle).
        ``stop_move_of`` : ticket de la position, obligatoire pour un ``MOVE_STOP``, sans quoi rien ne retient le
        déplacement suivant."""
        return self._submit(
            CallPriority.RECONCILIATION,
            RequestCategory.INFO,
            lambda: self._outstanding.open(command_id, query, opened_at=self._clock.now(), stop_move_of=stop_move_of),
        )

    def reconcile_outstanding(
        self,
        command_id: UUID,
        query: ReconcileQuery,
        *,
        exit_of: OrderCommand | ManagementCommand | None = None,
        keyring: HmacKeyRing | None = None,
    ) -> Future[ReconcileResult]:
        """Relit l'historique et consigne le résultat : clôture seulement sur un état sûr et confirmé. ``exit_of`` :
        la commande signée réconciliée, avec ``keyring`` ; ses lectures prennent la réserve des sorties si elle en est
        une (``Mt5Broker.exit_reads``, D4). Sans elle, la réconciliation est ordinaire."""
        if (exit_of is None) != (keyring is None):
            raise ValueError("la commande réconciliée et son trousseau se donnent ensemble")

        def job() -> ReconcileResult:
            self._ready()
            scope = nullcontext() if exit_of is None or keyring is None else self._broker.exit_reads(exit_of, keyring)
            with scope:
                result = reconcile(self._broker, query)
            self._outstanding.record(command_id, result)
            return result

        return self._submit(CallPriority.RECONCILIATION, RequestCategory.HISTORY, job)

    def resolve_outstanding(self, resolution: OwnerResolution) -> Future[None]:
        """Décision humaine consignée (PROBABLE, AMBIGUOUS, ou sans trace persistante) ; rien n'est envoyé."""
        return self._submit(
            CallPriority.RECONCILIATION, RequestCategory.INFO, lambda: self._outstanding.resolve(resolution)
        )
