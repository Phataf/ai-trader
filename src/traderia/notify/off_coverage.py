"""Relais de l'alerte d'un compte hors couverture (option (a) du propriétaire, accord provisoire).

Un compte qui n'est pas en mode couverture voit toute sa session refusée par le contrôle : aucun ordre, ni entrée ni
sortie. Ce relais porte l'alerte au propriétaire par le port ``Notifier`` existant (déduplication et limite de débit
comprises), et ne fait rien d'autre : le refus de la session est décidé avant lui et ne dépend jamais de la livraison.
``publish`` ne lève pas pour une panne du canal (contrat du port) et le relais n'expose rien que le contrôle lise pour
décider.

Règles de livraison, par compte, dans l'ordre des messages :

- l'accusé est l'issue rendue par le canal : ``SENT`` ou ``DUPLICATE`` (un double suppose un envoi réussi antérieur) ;
- un message non livré reste en attente et il est retenté à chaque ``retry`` ; un message n'est tenté qu'après la
  livraison (ou l'abandon) de ceux qui le précèdent pour ce compte : le début part toujours avant la fin ;
- un rappel remplace un début ou un rappel du même épisode encore en attente (le remplacement est journalisé) ; une fin
  ne remplace jamais rien, et rien ne remplace une fin ;
- le début et les rappels sont critiques tant que l'épisode est actif (aucune fin publiée) : non livrés, même limités
  en débit, ils ne sont jamais abandonnés ; après la fin, ils suivent les bornes H-NOTIFY-MAX-ATTEMPTS et
  H-NOTIFY-MAX-AGE-SECONDS, comme la fin elle-même ; un abandon est journalisé en erreur.

Les journaux portent la sorte, la référence interne, le moment de l'épisode, la tentative et l'issue ; jamais le
texte du message. L'horloge est injectée.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Final

from traderia.core.ports import Clock
from traderia.observability.logging import get_logger

from .delivery import H_NOTIFY_MAX_AGE_SECONDS, H_NOTIFY_MAX_ATTEMPTS, DeliveryOutcome, DeliveryStatus, Notifier
from .messages import Notification, NotificationKind, OffCoverageEpisode

_DELIVERED: Final = frozenset({DeliveryStatus.SENT, DeliveryStatus.DUPLICATE, DeliveryStatus.ACCEPTED})
_ALERTS: Final = frozenset({OffCoverageEpisode.STARTED, OffCoverageEpisode.REPEATED})


@dataclass(slots=True)
class _Pending:
    notification: Notification
    first_at: datetime
    attempts: int = 0
    outcome: DeliveryOutcome | None = None


def _ref(notification: Notification) -> str:
    ref = notification.account_ref
    if ref is None:  # garanti par Notification pour la sorte OFF_COVERAGE
        raise RuntimeError("alerte hors couverture sans référence")
    return ref


def _episode(notification: Notification) -> OffCoverageEpisode:
    episode = notification.episode
    if episode is None:  # garanti par Notification pour la sorte OFF_COVERAGE
        raise RuntimeError("alerte hors couverture sans moment d'épisode")
    return episode


class OffCoverageRelay:
    def __init__(self, notifier: Notifier, clock: Clock) -> None:
        self._notifier = notifier
        self._clock = clock
        self._queues: dict[str, list[_Pending]] = {}
        self._ended: set[tuple[str, datetime | None]] = set()
        self._abandoned: list[str] = []
        self.abandoned_total = 0

    def pending(self, account_ref: str) -> tuple[Notification, ...]:
        """Messages en attente pour ce compte, dans l'ordre où ils partiront."""
        return tuple(p.notification for p in self._queues.get(account_ref, ()))

    def publish(self, notification: Notification) -> DeliveryOutcome | None:
        """Met le message en file pour son compte et tente la file dans l'ordre. Rend l'issue de ce message, ou
        ``None`` s'il attend derrière un message antérieur non livré du même compte."""
        if notification.kind is not NotificationKind.OFF_COVERAGE:
            raise ValueError("relais : alerte hors couverture seulement")
        ref = _ref(notification)
        episode = _episode(notification)
        queue = self._queues.setdefault(ref, [])
        if episode is OffCoverageEpisode.ENDED:
            self._ended.add((ref, notification.episode_started_at))
        self._supersede(queue, notification)
        entry = _Pending(notification, self._clock.now())
        queue.append(entry)
        self._flush(ref)
        self._forget_if_idle(ref)
        return entry.outcome

    def retry(self) -> tuple[str, ...]:
        """Retente chaque file ; rend les clés des messages abandonnés pendant cet appel."""
        self._abandoned = []
        for ref in list(self._queues):
            self._flush(ref)
            self._forget_if_idle(ref)
        return tuple(self._abandoned)

    def _supersede(self, queue: list[_Pending], notification: Notification) -> None:
        """Un rappel remplace un début ou un rappel du même épisode encore en attente ; un message identique remplace
        sa copie en attente. Une fin n'est jamais remplacée."""
        for index, pending in enumerate(queue):
            older = pending.notification
            same_key = older.dedup_key == notification.dedup_key
            same_episode_alert = (
                _episode(notification) is OffCoverageEpisode.REPEATED
                and _episode(older) in _ALERTS
                and older.episode_started_at == notification.episode_started_at
            )
            if same_key or same_episode_alert:
                del queue[index]
                get_logger(__name__).warning(
                    "off_coverage.delivery_superseded",
                    account_ref=_ref(older),
                    episode=_episode(older).value,
                    by=_episode(notification).value,
                    attempts=pending.attempts,
                )
                return

    def _critical(self, notification: Notification) -> bool:
        return (
            _episode(notification) in _ALERTS
            and (_ref(notification), notification.episode_started_at) not in self._ended
        )

    def _flush(self, ref: str) -> None:
        queue = self._queues.get(ref, [])
        max_age = timedelta(seconds=H_NOTIFY_MAX_AGE_SECONDS)
        while queue:
            head = queue[0]
            critical = self._critical(head.notification)
            expired = self._clock.now() - head.first_at >= max_age or head.attempts >= H_NOTIFY_MAX_ATTEMPTS
            if not critical and expired:
                self._abandon(queue, head)
                continue
            head.attempts += 1
            head.outcome = self._notifier.send(head.notification)
            if head.outcome.status in _DELIVERED:
                queue.pop(0)
                if head.attempts > 1:
                    get_logger(__name__).info(
                        "off_coverage.delivery_recovered",
                        account_ref=ref,
                        episode=_episode(head.notification).value,
                        attempt=head.attempts,
                    )
                continue
            self._log_failure(head, critical=critical)
            if not critical and head.attempts >= H_NOTIFY_MAX_ATTEMPTS:
                self._abandon(queue, head)
                continue
            return

    def _abandon(self, queue: list[_Pending], pending: _Pending) -> None:
        queue.remove(pending)
        self.abandoned_total += 1
        self._abandoned.append(pending.notification.dedup_key)
        get_logger(__name__).error(
            "off_coverage.delivery_abandoned",
            account_ref=_ref(pending.notification),
            episode=_episode(pending.notification).value,
            attempts=pending.attempts,
            first_at=pending.first_at.isoformat(),
        )

    def _log_failure(self, pending: _Pending, *, critical: bool) -> None:
        outcome = pending.outcome
        if outcome is None:  # une tentative vient d'avoir lieu
            raise RuntimeError("issue d'envoi absente")
        log = get_logger(__name__)
        emit = log.error if critical else log.warning
        emit(
            "off_coverage.delivery_failed",
            kind=pending.notification.kind.value,
            account_ref=_ref(pending.notification),
            episode=_episode(pending.notification).value,
            attempt=pending.attempts,
            status=outcome.status.value,
            reason=None if outcome.reason is None else outcome.reason.value,
            critical=critical,
        )

    def _forget_if_idle(self, ref: str) -> None:
        """Une file vide est oubliée, avec les fins d'épisode qui n'ont plus de message en attente."""
        if self._queues.get(ref):
            return
        self._queues.pop(ref, None)
        self._ended = {(r, started) for r, started in self._ended if r != ref}


__all__ = ["OffCoverageRelay"]
