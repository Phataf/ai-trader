"""Voit une panne de Telegram même quand il n'y a rien à dire, et la dit par courriel (ADR 0058, question 7).

**Seul un message compte.** Refusé, il fait partir les dix minutes ; accepté, il rouvre les entrées. Deux moyens en font
partir un, sans son, quand rien d'autre ne part :

- **quatre heures** sans message accepté par Telegram, ou aucun depuis le démarrage ;
- **un appel léger refusé.** Il part toutes les deux minutes et n'écrit rien au propriétaire. À lui seul, il ne ferme et
  ne rouvre rien : il prouve que Telegram répond avec notre clé pour ses salons, pas qu'un message passerait.

Tant que Telegram refuse, l'essai repart toutes les deux minutes : la fin de la panne se voit donc vite.

**Le courriel dit la panne et sa fin**, après deux minutes, et seulement si un essai a été refusé aussi : un message que
Telegram refuserait toujours pour sa forme n'est pas une panne. Le courriel a son propre essai, une fois par jour ;
Telegram dit sa panne.

**Après un redémarrage**, le premier essai de chaque canal attend deux minutes, et les entrées restent fermées jusqu'à
un message accepté. Un veilleur qui redémarre en boucle n'envoie donc pas plus d'un essai par canal et par deux minutes.
Au tout premier lancement, l'essai part aussitôt, sauf si le disque refuse déjà d'écrire : rien ne distingue alors ce
lancement d'une boucle.

**Un journal qui ne s'écrit plus se dit**, après deux minutes de refus du disque, par Telegram, sinon par courriel.

« Accepté » ne veut pas dire « reçu » : un téléphone éteint ne se voit pas ici.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Final, Protocol

from traderia.core.ids import uuid7
from traderia.core.ports import Clock

from .channel_texts import (
    CHECK_TEXT,
    EMAIL_BACK,
    EMAIL_DOWN,
    ENTRIES_CLOSE_AFTER,
    KEPT_AGAIN,
    NOT_KEPT,
    telegram_outage,
)
from .delivery import DeliveryOutcome, DeliveryStatus
from .grouping import Notice
from .incidents import EMAIL_AFTER, AlertJournal, Channel, ChannelName, Event, Nature

TELEGRAM_EVERY: Final = timedelta(hours=4)
EMAIL_EVERY: Final = timedelta(days=1)
CALL_EVERY: Final = timedelta(minutes=2)
"""Entre deux appels légers et, pendant une panne, entre deux essais."""
EXTRA_EVERY: Final = timedelta(minutes=10)
"""L'appel léger échoue mais les messages passent : pas plus d'un essai de ce fait par dix minutes."""
EMAIL_REFUSALS: Final = 3
TELEGRAM_KIND: Final = "channel_down:telegram"
EMAIL_KIND: Final = "channel_down:email"
DISK_KIND: Final = "alerts:not_kept"
_BUSY_SECONDS: Final = 30.0


class TelegramLine(Channel, Protocol):
    """Telegram, avec son appel léger. ``call`` ne lève pas pour une panne : ``SENT`` si chaque salon l'accepte."""

    def call(self, *, at: float) -> DeliveryOutcome: ...


class Age:
    """Depuis quand une heure du journal date. Elle survit à un redémarrage ; l'horloge sans recul compte encore quand
    l'heure du poste recule."""

    def __init__(self, limit: timedelta, monotonic: Callable[[], float]) -> None:
        self._limit, self._monotonic = limit, monotonic
        self._stamp: datetime | None = None
        self._seen = 0.0

    def over(self, stamp: datetime, now: datetime) -> bool:
        if stamp != self._stamp:
            self._stamp, self._seen = stamp, self._monotonic()
        aged = now - stamp
        if aged < timedelta(0) or aged >= self._limit:  # dans le futur, une heure ne prouve rien
            return True
        return self._monotonic() - self._seen >= self._limit.total_seconds()


class ChannelWatch:
    """À appeler à chaque tour, **juste avant** ``incidents.Dispatcher.run_once`` : le courriel part au même tour."""

    def __init__(
        self,
        journal: AlertJournal,
        *,
        telegram: TelegramLine,
        with_email: bool,
        clock: Clock,
        monotonic: Callable[[], float],
    ) -> None:
        self._journal, self._telegram, self._with_email = journal, telegram, with_email
        self._clock, self._monotonic = clock, monotonic
        self._silence = Age(TELEGRAM_EVERY, monotonic)
        self._outage, self._closing = Age(EMAIL_AFTER, monotonic), Age(ENTRIES_CLOSE_AFTER, monotonic)
        self._email_silence = Age(EMAIL_EVERY, monotonic)
        self._call_from = self._extra_from = monotonic()
        first = journal.accepted_at(ChannelName.TELEGRAM) is None and journal.retry()
        self._quiet_until = monotonic() + (0.0 if first else CALL_EVERY.total_seconds())
        self._check_from = self._quiet_until
        self._unkept_since: float | None = None
        self._disk_from = monotonic()
        self._key: str | None = None  # le même essai garde sa clé tant qu'il n'est pas accepté
        self._check_refused = False

    def run_once(self) -> None:
        self._try_telegram(self._monotonic())
        self._tell_outage()
        self._tell_disk(self._monotonic())
        if self._with_email:
            self._check_email()
            self._tell_email()

    # --- Telegram

    def _try_telegram(self, now: float) -> None:
        accepted = self._journal.accepted_at(ChannelName.TELEGRAM)
        failing = self._journal.remote_failing_since is not None or not self._journal.proven(ChannelName.TELEGRAM)
        if failing or accepted is None or self._silence.over(accepted, self._clock.now()):
            if now >= self._check_from:
                self._check(now)
        elif now >= self._call_from and not self._called(now) and now >= self._extra_from and self._check(now):
            self._extra_from = now + EXTRA_EVERY.total_seconds()

    def _called(self, now: float) -> bool:
        outcome = self._telegram.call(at=now)
        self._call_from = now + max(CALL_EVERY.total_seconds(), outcome.retry_after_seconds or 0)
        return outcome.status is DeliveryStatus.SENT

    def _check(self, now: float) -> bool:
        """Un vrai message, sans son. Vrai si Telegram l'a accepté."""
        if self._key is None:
            self._key = str(uuid7())
        outcome = self._telegram.send(CHECK_TEXT, at=now, key=self._key)
        asked = outcome.retry_after_seconds or 0
        if outcome.status is DeliveryStatus.SENT:
            self._journal.sent((), ChannelName.TELEGRAM, self._clock.now())
            self._key, self._check_refused, self._check_from = None, False, now
            return True
        if outcome.status is DeliveryStatus.FAILED:
            self._journal.failed((), ChannelName.TELEGRAM, self._clock.now(), outcome.reason)
            self._check_refused = True
            self._check_from = now + max(CALL_EVERY.total_seconds(), asked)
        else:  # rien n'est parti : ni un refus, ni une preuve
            self._check_refused = self._check_refused or asked > 0  # sauf si c'est Telegram qui demande d'attendre
            self._check_from = now + max(_BUSY_SECONDS, asked)
        return False

    def _tell_outage(self) -> None:
        since, now = self._journal.remote_failing_since, self._clock.now()
        told = self._journal.current(TELEGRAM_KIND)
        if told is not None and told.detail is not None and (since is None or told.detail != since.isoformat()):
            begun = datetime.fromisoformat(told.detail)
            ended = self._journal.accepted_at(ChannelName.TELEGRAM) or now
            text = telegram_outage(begun, ended, now)
            self._journal.change([told], Event.CLOSED, text, detail=f"{told.detail}/{ended.isoformat()}")
            told = None
        if since is None or told is not None or not self._with_email:
            return
        lasting, closing = self._outage.over(since, now), self._closing.over(since, now)
        if closing or (lasting and self._check_refused):  # les entrées ne se ferment jamais sans le dire
            notice = Notice(kind=TELEGRAM_KIND, text=telegram_outage(since, None, now), urgent=True)
            self._journal.open(notice, nature=Nature.TELEGRAM_DOWN, detail=since.isoformat())

    # --- le journal des alertes lui-même

    def _tell_disk(self, now: float) -> None:
        """Une écriture manquée peut être un hasard : elle se réessaie, et ne se dit qu'après deux minutes."""
        told = self._journal.current(DISK_KIND)
        if self._journal.kept or (now >= self._disk_from and self._journal.retry()):
            self._unkept_since = None
            if told is not None:
                self._journal.change([told], Event.CLOSED, KEPT_AGAIN)
            return
        if now >= self._disk_from:
            self._disk_from = now + _BUSY_SECONDS
        if self._unkept_since is None:
            self._unkept_since = now
        if told is None and now - self._unkept_since >= CALL_EVERY.total_seconds():
            self._journal.open(Notice(kind=DISK_KIND, text=NOT_KEPT, urgent=True), nature=Nature.ALERTS_NOT_KEPT)

    # --- le courriel de secours

    def _check_email(self) -> None:
        """Pas pendant une panne de Telegram : « rien à faire » serait faux, et personne ne pourrait dire l'échec."""
        if self._journal.remote_failing_since is not None or self._monotonic() < self._quiet_until:
            return
        if any(one.nature is Nature.EMAIL_CHECK for one in self._journal.waiting()):
            return
        accepted = self._journal.accepted_at(ChannelName.EMAIL)
        if accepted is None or self._email_silence.over(accepted, self._clock.now()):
            notice = Notice(kind="channel_check:email", text=CHECK_TEXT, urgent=False)
            self._journal.change([self._journal.open(notice, nature=Nature.EMAIL_CHECK)], Event.CLOSED, None)

    def _tell_email(self) -> None:
        told, refusals = self._journal.current(EMAIL_KIND), self._journal.refusals(ChannelName.EMAIL)
        if told is None and refusals >= EMAIL_REFUSALS:
            self._journal.open(Notice(kind=EMAIL_KIND, text=EMAIL_DOWN, urgent=False), nature=Nature.EMAIL_DOWN)
        elif told is not None and refusals == 0:
            self._journal.change([told], Event.CLOSED, EMAIL_BACK)


__all__ = [
    "CALL_EVERY",
    "DISK_KIND",
    "EMAIL_EVERY",
    "EMAIL_KIND",
    "EMAIL_REFUSALS",
    "EXTRA_EVERY",
    "TELEGRAM_EVERY",
    "TELEGRAM_KIND",
    "Age",
    "ChannelWatch",
    "TelegramLine",
]
