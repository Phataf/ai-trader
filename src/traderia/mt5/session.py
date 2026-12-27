"""Session du connecteur : connexion, reconnexion avec attente croissante, pause et alerte (ADR 0003, AC1-10).

- Le mot de passe est lu dans le coffre-fort (``SecretStore`` cloisonné au compte) à CHAQUE tentative, passé à
  ``connect`` et jamais conservé ni journalisé.
- Attente exponentielle à partir de ``initial_seconds``, plafonnée à ``max_seconds``, avec une gigue de
  ± ``jitter_fraction`` tirée d'un générateur injecté : jamais de boucle agressive.
- Au-delà de ``max_in_10_minutes`` tentatives sur dix minutes glissantes : PAUSE jusqu'à ce que la fenêtre se vide,
  et alerte (une par pause).
- Erreur PERMANENTE (identifiants refusés, compte non conforme, code inconnu) : ARRÊT, aucune nouvelle tentative
  jusqu'à ``resume()`` décidé par un humain.
- Toute connexion réussie revérifie le compte (``connect``). Une réconciliation est exigée avant tout
  nouvel ordre au démarrage du processus (l'état du courtier y est inconnu : une issue du processus précédent a pu
  rester en suspens) et après chaque reconnexion (``reconciliation_required``).
- Les tentatives sont consignées AVANT d'être faites dans le journal des budgets (``BudgetJournal``), relu au
  démarrage : une boucle de redémarrages du processus ne contourne ni l'attente ni la pause. Journal illisible : on
  suppose la fenêtre de dix minutes pleine (pause et alerte).

``SupervisedSession`` et ``SupervisedAccount`` disent tout ce que la surveillance demande à un courtier et à un compte.
Ce module n'importe donc pas l'adaptateur réel : le service XM en développement l'emploie avec le courtier factice
(ADR 0058, § 3).
"""

from __future__ import annotations

import random
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

from traderia.core.contracts.compliance import ReconnectPolicy
from traderia.core.ports import BrokerConnectionError, SecretStore, SecretValue
from traderia.observability.logging import get_logger

from .errors import ErrorKind
from .rate_limit import BudgetJournal, BudgetJournalError, restored_ages

_log = get_logger(__name__)

WINDOW_SECONDS = 600.0
CONNECT_KEY = "session:connect"


class SupervisedSession(Protocol):
    @property
    def session_open(self) -> bool: ...

    @property
    def verified(self) -> bool: ...

    def connect(self, login: int, server: str, password: SecretValue) -> None:
        """Ouvre la session et vérifie le compte. ``BrokerConnectionError`` sinon ; son ``kind`` dit si une nouvelle
        tentative est permise, et sans lui elle ne l'est pas."""
        ...

    def mark_lost(self) -> None:
        """Le terminal ne répond plus : la session est tenue pour perdue jusqu'à la prochaine connexion vérifiée."""
        ...


class SupervisedAccount(Protocol):
    @property
    def account_ref(self) -> str: ...

    @property
    def login(self) -> int: ...

    @property
    def server(self) -> str: ...

    @property
    def secret_ref(self) -> str: ...

    def require_filled(self) -> SupervisedAccount: ...


class SessionState(StrEnum):
    DISCONNECTED = "DISCONNECTED"
    CONNECTED = "CONNECTED"
    WAITING = "WAITING"  # attente avant la prochaine tentative
    PAUSED = "PAUSED"  # trop de tentatives en dix minutes : pause et alerte
    STOPPED = "STOPPED"  # erreur permanente : intervention humaine


class SessionEventKind(StrEnum):
    CONNECTED = "CONNECTED"
    RECONNECTED = "RECONNECTED"
    ATTEMPT_FAILED = "ATTEMPT_FAILED"
    PAUSED = "PAUSED"
    STOPPED = "STOPPED"


@dataclass(frozen=True, slots=True)
class SessionEvent:
    kind: SessionEventKind
    attempt: int
    detail: str = ""
    retry_in_seconds: float | None = None
    alert: bool = False


class ReconnectPendingError(BrokerConnectionError):
    """Session indisponible au terme de l'attente permise (tentatives en cours, pause ou arrêt)."""

    def __init__(self, state: SessionState) -> None:
        super().__init__(f"session MT5 indisponible ({state})")
        self.state = state


class Backoff:
    """Attente exponentielle avec gigue : initial x 2^n, plafonnée, ± gigue."""

    def __init__(self, policy: ReconnectPolicy, rng: random.Random) -> None:
        self._policy = policy
        self._rng = rng
        self._failures = 0

    def reset(self) -> None:
        self._failures = 0

    def next_delay(self) -> float:
        policy = self._policy
        base = min(float(policy.max_seconds), float(policy.initial_seconds) * 2.0 ** min(self._failures, 30))
        self._failures += 1
        jitter = base * float(policy.jitter_fraction) * self._rng.uniform(-1.0, 1.0)
        return min(float(policy.max_seconds), max(float(policy.initial_seconds), base + jitter))


class SessionSupervisor:
    """Tient la session d'un compte de démo ; appelé par le fil unique du connecteur avant chaque requête."""

    def __init__(
        self,
        broker: SupervisedSession,
        account: SupervisedAccount,
        secrets: SecretStore,
        policy: ReconnectPolicy,
        *,
        monotonic: Callable[[], float],
        sleep: Callable[[float], None],
        rng: random.Random,
        on_event: Callable[[SessionEvent], None] | None = None,
        journal: BudgetJournal | None = None,
        wall_clock: Callable[[], datetime] | None = None,
    ) -> None:
        if (journal is None) != (wall_clock is None):
            raise ValueError("journal des budgets et horloge murale vont ensemble")
        self._broker = broker
        self._account = account.require_filled()
        self._secrets = secrets
        self._policy = policy
        self._monotonic = monotonic
        self._sleep = sleep
        self._backoff = Backoff(policy, rng)
        self._on_event = on_event
        self._journal = journal
        self._wall_clock = wall_clock
        self._attempts: deque[float] = deque(self._restore_attempts())
        self._attempt_count = 0
        self._retry_at = 0.0
        self._paused_alerted = False
        self._ever_connected = False
        self.state = SessionState.DISCONNECTED
        self.reconciliation_required = True  # démarrage : état du courtier inconnu
        self.events: list[SessionEvent] = []

    def _restore_attempts(self) -> list[float]:
        if self._journal is None or self._wall_clock is None:
            return []
        now, wall = self._monotonic(), self._wall_clock()
        entries = self._journal.since(wall - timedelta(seconds=WINDOW_SECONDS))
        ages = restored_ages(entries, wall, WINDOW_SECONDS)
        if ages is None:  # journal illisible : fenêtre supposée pleine
            return [now] * self._policy.max_in_10_minutes
        return sorted(now - age for age in ages.get(CONNECT_KEY, ()))

    def _emit(self, event: SessionEvent) -> None:
        self.events.append(event)
        log = _log.error if event.alert else _log.info
        log(
            "mt5_session_event",
            account_ref=self._account.account_ref,
            kind=str(event.kind),
            attempt=event.attempt,
            detail=event.detail,
            retry_in_seconds=event.retry_in_seconds,
        )
        if self._on_event is not None:
            self._on_event(event)

    def resume(self) -> None:
        """Lève l'arrêt après une erreur permanente (décision humaine, cause corrigée)."""
        if self.state is SessionState.STOPPED:
            self.state = SessionState.DISCONNECTED
            self._backoff.reset()
            self._retry_at = 0.0

    def acknowledge_reconciliation(self) -> None:
        self.reconciliation_required = False

    def _window_full(self, now: float) -> bool:
        while self._attempts and self._attempts[0] <= now - WINDOW_SECONDS:
            self._attempts.popleft()
        return len(self._attempts) >= self._policy.max_in_10_minutes

    def attempt(self) -> SessionState:
        """Une étape, sans dormir : tente la connexion si elle est permise maintenant."""
        if self.state is SessionState.STOPPED:
            return self.state
        if self._broker.session_open and self._broker.verified:
            self.state = SessionState.CONNECTED
            return self.state
        now = self._monotonic()
        if now < self._retry_at:
            return self.state
        if self._window_full(now):
            self._retry_at = self._attempts[0] + WINDOW_SECONDS
            if not self._paused_alerted:
                self._paused_alerted = True
                self._emit(
                    SessionEvent(
                        SessionEventKind.PAUSED,
                        self._attempt_count,
                        f"plus de {self._policy.max_in_10_minutes} tentatives en dix minutes",
                        self._retry_at - now,
                        alert=True,
                    )
                )
            self.state = SessionState.PAUSED
            return self.state
        return self._try_connect(now)

    def _try_connect(self, now: float) -> SessionState:
        if self._journal is not None and self._wall_clock is not None:
            try:
                self._journal.record((CONNECT_KEY,), self._wall_clock())
            except BudgetJournalError as exc:  # tentative non consignée : elle n'a pas lieu
                delay = self._backoff.next_delay()
                self._retry_at = now + delay
                self.state = SessionState.WAITING
                self._emit(SessionEvent(SessionEventKind.ATTEMPT_FAILED, self._attempt_count, str(exc), delay, True))
                return self.state
        self._attempts.append(now)
        self._attempt_count += 1
        try:
            self._broker.connect(self._account.login, self._account.server, self._secrets.get(self._account.secret_ref))
        except BrokerConnectionError as exc:
            kind = getattr(exc, "kind", ErrorKind.PERMANENT)
            if kind is ErrorKind.PERMANENT:
                self.state = SessionState.STOPPED
                self._emit(SessionEvent(SessionEventKind.STOPPED, self._attempt_count, str(exc), alert=True))
                return self.state
            delay = self._backoff.next_delay()
            self._retry_at = now + delay
            self.state = SessionState.WAITING
            self._emit(SessionEvent(SessionEventKind.ATTEMPT_FAILED, self._attempt_count, str(exc), delay))
            return self.state
        self._backoff.reset()
        self._paused_alerted = False
        self.state = SessionState.CONNECTED
        if self._ever_connected:
            self.reconciliation_required = True
            self._emit(SessionEvent(SessionEventKind.RECONNECTED, self._attempt_count))
        else:
            self._emit(SessionEvent(SessionEventKind.CONNECTED, self._attempt_count))
        self._ever_connected = True
        return self.state

    def ensure_connected(self, *, max_wait_seconds: float) -> None:
        """Tente, puis attend la prochaine tentative permise, jusqu'à ``max_wait_seconds`` ; lève sinon."""
        deadline = self._monotonic() + max_wait_seconds
        while True:
            state = self.attempt()
            if state is SessionState.CONNECTED:
                return
            now = self._monotonic()
            if state is SessionState.STOPPED or self._retry_at > deadline:
                raise ReconnectPendingError(state)
            self._sleep(max(0.0, self._retry_at - now))
