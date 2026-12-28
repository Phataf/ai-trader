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

Arrêt d'urgence (tâche 4.11, E6), si une source de lecture est fournie :

- Le niveau vient de ``tia.kill_switch_states`` (niveau et instant seulement, sous ``tia_ui`` ; jamais le motif).
- La première lecture lisible sert de référence. Si elle vaut ``CLOSE_ALL_AND_LOCK``, une alerte critique part aussitôt
  (« ALERTE – … actif au démarrage du chien de garde ») ; si elle vaut ``PAUSE_ENTRIES``, la pause est notifiée, sans
  ce mot ; ``NONE`` reste silencieux (correction de la PR n° 94, arbitrage du propriétaire du 2026-12-17, 15:42).
- Ensuite, un passage à ``PAUSE_ENTRIES`` ou à ``CLOSE_ALL_AND_LOCK`` est notifié une fois, avec la mention « origine
  non lue » : l'origine n'est pas lisible et n'est jamais inventée. Le message daté de l'instant du changement de
  niveau dit qu'une pause ne ferme rien et qu'un arrêt demande une fermeture non confirmée.
- Le retour à ``NONE`` (réarmement par document signé) est journalisé, sans notification : la liste fermée des
  messages ne contient pas de sorte « réarmement ».
- Une lecture impossible ou une valeur inconnue n'est pas un niveau : elle est journalisée et le dernier niveau lu est
  gardé, si bien qu'une pause déjà notifiée ne l'est pas une seconde fois après une lecture manquée.

Envoi (correction de la PR n° 94) :

- Une notification dont l'issue est ``FAILED`` ou ``RATE_LIMITED`` est mise en attente, au plus une par sujet
  (``kill_switch`` ou ``state:<service>``) ; une notification plus récente du même sujet remplace l'ancienne
  (``watchdog.delivery_superseded``). ``DUPLICATE`` vaut livraison.
- À chaque relevé, les envois en attente sont retentés avant les nouveaux ; l'intervalle du relevé fait l'espacement.
  Chaque échec est journalisé (``watchdog.delivery_failed``, sujet, tentative, issue et raison en liste fermée) ;
  aucun n'est silencieux.
- Bornes, hypothèses nommées non signées : ``H_NOTIFY_MAX_ATTEMPTS`` tentatives et ``H_NOTIFY_MAX_AGE_SECONDS``
  secondes ; au-delà, l'abandon est journalisé en erreur (``watchdog.delivery_abandoned``). L'alerte d'un arrêt ne se
  périme jamais tant que l'arrêt reste actif : elle est retentée à chaque relevé et chaque échec est une erreur.
- La mémoire des envois vit dans le processus : après un redémarrage, l'alerte de démarrage repart, ce qui est voulu ;
  une déduplication persistante demanderait une table, donc une migration (tâche à part).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Final
from uuid import UUID

from traderia.core.contracts.enums import ClockCheck, KillSwitchLevel, ServiceState
from traderia.core.contracts.ops import OpsHealthReport
from traderia.core.ids import uuid7
from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

from .delivery import H_NOTIFY_MAX_AGE_SECONDS, H_NOTIFY_MAX_ATTEMPTS, DeliveryOutcome, DeliveryStatus, Notifier
from .messages import (
    Notification,
    NotificationKind,
    entries_paused_origin_unread,
    state_changed,
    trading_stopped_origin_unread,
)

MAX_INTERVAL_SECONDS: Final = 3600.0
KILL_SWITCH_SUBJECT: Final = "kill_switch"
_DELIVERED: Final = frozenset({DeliveryStatus.SENT, DeliveryStatus.DUPLICATE, DeliveryStatus.ACCEPTED})

ReportSource = Callable[[], OpsHealthReport]
Wait = Callable[[float], bool]
"""Attend ``seconds`` ; rend ``True`` si l'arrêt est demandé (sémantique de ``threading.Event.wait``)."""


@dataclass(frozen=True, slots=True)
class KillSwitchReading:
    """Lecture du niveau de l'arrêt d'urgence. ``level`` à ``None`` : lecture impossible, absente ou valeur inconnue."""

    level: KillSwitchLevel | None
    since: datetime | None


KillSwitchSource = Callable[[], KillSwitchReading]


@dataclass(frozen=True, slots=True)
class KillSwitchChange:
    previous: KillSwitchLevel | None  # ``None`` : niveau actif dès la première lecture lisible (démarrage)
    current: KillSwitchLevel
    outcome: DeliveryOutcome | None  # ``None`` : retour à ``NONE``, journalisé sans notification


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
    kill_switch: KillSwitchChange | None = None
    pending: int = 0  # envois en attente après ce relevé
    abandoned: tuple[str, ...] = ()  # sujets abandonnés pendant ce relevé (bornes atteintes)


@dataclass(slots=True)
class _Pending:
    notification: Notification
    attempts: int
    first_at: datetime


class Watchdog:
    def __init__(
        self,
        source: ReportSource,
        notifier: Notifier,
        clock: Clock,
        *,
        instance_id: UUID | None = None,
        kill_switch: KillSwitchSource | None = None,
    ) -> None:
        self._source = source
        self._notifier = notifier
        self._clock = clock
        self.instance_id = instance_id if instance_id is not None else uuid7()
        self.kill_switch_source = kill_switch
        self._last: dict[str, ServiceState] | None = None
        self._last_level: KillSwitchLevel | None = None
        self._pending: dict[str, _Pending] = {}
        self.abandoned_total = 0

    @property
    def pending(self) -> int:
        """Nombre d'envois en attente d'une nouvelle tentative."""
        return len(self._pending)

    @property
    def stop_asked(self) -> bool:
        """Un arrêt d'urgence « tout fermer » est demandé, ou aucun niveau n'a encore été lu : dans ce doute, les
        alertes qui en dépendent sont urgentes. Une lecture manquée garde le dernier niveau lu."""
        return self._last_level in (None, KillSwitchLevel.CLOSE_ALL_AND_LOCK)

    def tick(self) -> Tick:
        report = self._source()
        current: dict[str, ServiceState] = {h.service: h.state for h in report.services}
        log = get_logger(__name__)
        reading = self._read_kill_switch()
        level_now = reading.level if reading is not None and reading.level is not None else self._last_level
        abandoned = self._retry_pending(level_now)
        change = self._watch_kill_switch(reading, report.generated_at_utc)
        if self._last is None:
            self._last = current
            log.info("watchdog.baseline", instance_id=str(self.instance_id), clock_check=report.clock_check.value)
            return Tick(
                baseline=True,
                clock_check=report.clock_check,
                transitions=(),
                kill_switch=change,
                pending=self.pending,
                abandoned=abandoned,
            )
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
            outcome = self._send(f"state:{service}", notification)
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
        return Tick(
            baseline=False,
            clock_check=report.clock_check,
            transitions=tuple(transitions),
            kill_switch=change,
            pending=self.pending,
            abandoned=abandoned,
        )

    def _read_kill_switch(self) -> KillSwitchReading | None:
        if self.kill_switch_source is None:
            return None
        reading = self.kill_switch_source()
        if reading.level is None:
            get_logger(__name__).warning("watchdog.kill_switch_unread", instance_id=str(self.instance_id))
        return reading

    def _watch_kill_switch(self, reading: KillSwitchReading | None, report_time: datetime) -> KillSwitchChange | None:
        if reading is None or reading.level is None:
            return None
        log = get_logger(__name__)
        previous, current = self._last_level, reading.level
        self._last_level = current
        if previous is None and current is KillSwitchLevel.NONE:
            log.info("watchdog.kill_switch_baseline", instance_id=str(self.instance_id), level=current.value)
            return None
        if current is previous:
            return None
        at = _utc(reading.since, report_time)
        at_start = previous is None
        notification: Notification | None = None
        if current is KillSwitchLevel.PAUSE_ENTRIES:
            notification = entries_paused_origin_unread(at, at_start=at_start)
        elif current is KillSwitchLevel.CLOSE_ALL_AND_LOCK:
            notification = trading_stopped_origin_unread(at, at_start=at_start)
        outcome = None if notification is None else self._send(KILL_SWITCH_SUBJECT, notification)
        log.info(
            "watchdog.kill_switch_active_at_start" if at_start else "watchdog.kill_switch",
            instance_id=str(self.instance_id),
            previous=None if previous is None else previous.value,
            current=current.value,
            delivery=None if outcome is None else outcome.status.value,
        )
        return KillSwitchChange(previous, current, outcome)

    def _critical(self, notification: Notification, level: KillSwitchLevel | None) -> bool:
        """Alerte d'arrêt tant que l'arrêt reste actif : elle ne se périme jamais."""
        return notification.kind is NotificationKind.STOP and level is KillSwitchLevel.CLOSE_ALL_AND_LOCK

    def _send(self, subject: str, notification: Notification) -> DeliveryOutcome:
        """Premier envoi d'une notification ; un échec la met en attente, à la place d'une plus ancienne du sujet."""
        log = get_logger(__name__)
        older = self._pending.pop(subject, None)
        if older is not None:
            log.warning(
                "watchdog.delivery_superseded",
                instance_id=str(self.instance_id),
                subject=subject,
                kind=older.notification.kind.value,
                attempts=older.attempts,
            )
        outcome = self._notifier.send(notification)
        if outcome.status not in _DELIVERED:
            self._pending[subject] = _Pending(notification, 1, self._clock.now())
            self._log_failure(
                subject, notification, 1, outcome, critical=self._critical(notification, self._last_level)
            )
        return outcome

    def _retry_pending(self, level: KillSwitchLevel | None) -> tuple[str, ...]:
        """Retente chaque envoi en attente, dans les bornes ; rend les sujets abandonnés pendant ce relevé."""
        log = get_logger(__name__)
        abandoned: list[str] = []
        max_age = timedelta(seconds=H_NOTIFY_MAX_AGE_SECONDS)
        for subject, pending in list(self._pending.items()):
            critical = self._critical(pending.notification, level)
            expired = self._clock.now() - pending.first_at >= max_age or pending.attempts >= H_NOTIFY_MAX_ATTEMPTS
            if not critical and expired:  # par exemple, une alerte d'arrêt après le réarmement
                abandoned.append(self._abandon(subject, pending))
                continue
            pending.attempts += 1
            outcome = self._notifier.send(pending.notification)
            if outcome.status in _DELIVERED:
                del self._pending[subject]
                log.info(
                    "watchdog.delivery_recovered",
                    instance_id=str(self.instance_id),
                    subject=subject,
                    kind=pending.notification.kind.value,
                    attempt=pending.attempts,
                )
                continue
            self._log_failure(subject, pending.notification, pending.attempts, outcome, critical=critical)
            if not critical and pending.attempts >= H_NOTIFY_MAX_ATTEMPTS:
                abandoned.append(self._abandon(subject, pending))
        return tuple(abandoned)

    def _abandon(self, subject: str, pending: _Pending) -> str:
        del self._pending[subject]
        self.abandoned_total += 1
        get_logger(__name__).error(
            "watchdog.delivery_abandoned",
            instance_id=str(self.instance_id),
            subject=subject,
            kind=pending.notification.kind.value,
            attempts=pending.attempts,
            first_at=pending.first_at.isoformat(),
        )
        return subject

    def _log_failure(
        self, subject: str, notification: Notification, attempt: int, outcome: DeliveryOutcome, *, critical: bool
    ) -> None:
        log = get_logger(__name__)
        emit = log.error if critical else log.warning
        emit(
            "watchdog.delivery_failed",
            instance_id=str(self.instance_id),
            subject=subject,
            kind=notification.kind.value,
            attempt=attempt,
            status=outcome.status.value,
            reason=None if outcome.reason is None else outcome.reason.value,
            critical=critical,
        )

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


def _utc(since: datetime | None, fallback: datetime) -> datetime:
    """Instant du changement de niveau en UTC ; sans instant à fuseau explicite, l'heure du relevé."""
    if since is None or since.utcoffset() is None:
        return fallback
    return since.astimezone(UTC)


__all__ = [
    "KILL_SWITCH_SUBJECT",
    "MAX_INTERVAL_SECONDS",
    "KillSwitchChange",
    "KillSwitchReading",
    "KillSwitchSource",
    "ReportSource",
    "Tick",
    "Transition",
    "Wait",
    "Watchdog",
]
