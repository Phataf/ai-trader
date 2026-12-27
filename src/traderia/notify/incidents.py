"""Voie d'alerte durable : le journal des incidents, la prise en charge et l'envoi (conception v4, règle v8).

**Écrire, puis envoyer.** Un incident s'écrit sur le poste avant tout envoi. Il survit donc à un redémarrage et à une
base coupée. Si l'écriture échoue, l'alerte part quand même, et ``AlertJournal.kept`` le dit.

**Rien n'est abandonné.** Un message refusé se représente après 30 secondes, 1, 2, 5, puis 10 minutes, sans fin.
« Accepté par un canal » ne veut pas dire « reçu par le propriétaire ».

- Un **incident** dure, change et finit. Son état est son dernier ``OPENED``, ``QUIET``, ``TO_CHECK`` ou ``CLOSED``.
- Un **message** le dit. Tant qu'il n'est pas parti, ce qui arrive ensuite au même incident s'y ajoute : un arrêt déjà
  fini se raconte en entier, en une fois.

Un enregistrement porte l'incident **et** son message : une coupure n'écrit jamais l'un sans l'autre. Le journal ne
contient ni compte, ni serveur, ni position, ni prix, ni salon, ni texte d'erreur.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any, Final, Protocol

from traderia.core.contracts.enums import KillSwitchLevel, ServiceState
from traderia.core.ids import uuid7
from traderia.core.ports import Clock, SystemClock
from traderia.observability.logging import get_logger
from traderia.storage.chained_log import ChainedLog, ChainIntegrityError, LockTimeoutError, file_lock

from .delivery import DeliveryOutcome, DeliveryStatus, FailureReason
from .grouping import ALONE, NAMED, PERIOD, Grouping, Notice
from .messages import Notification, NotificationKind, OffCoverageEpisode, render

_log = get_logger(__name__)

RETRY_DELAYS: Final = (30, 60, 120, 300, 600)
EMAIL_AFTER_REFUSALS: Final = 3
EMAIL_AFTER: Final = timedelta(minutes=2)
EMAIL_SPACING: Final = timedelta(minutes=2)
"""Entre deux courriels : le suivant regroupe ce qui attend. Une urgence n'attend pas ce délai."""
EMAIL_QUICK: Final = 10
"""Essais d'envoi en une heure. Au-delà, plus personne ne passe devant, et l'attente s'allonge : une boîte bloquée par
son fournisseur ne dirait plus rien pendant des heures. Valeur proposée, à accepter par le propriétaire."""
EMAIL_SPACING_BUSY: Final = timedelta(minutes=5)
_HOUR: Final = 3600.0
_PARTS: Final = 4
"""Phrases gardées pour un incident qui change pendant une longue coupure : la première, puis les dernières."""
_LOCK_SECONDS: Final = 5.0
_BUSY: Final = 30.0
_CHANNEL_DOWN: Final = frozenset({FailureReason.TRANSPORT, FailureReason.TIMEOUT})


class Nature(StrEnum):
    EXIT_WAITING = "EXIT_WAITING"
    EXITS_NOT_DECIDED = "EXITS_NOT_DECIDED"
    BOOK_UNREAD = "BOOK_UNREAD"
    SERVICE_SILENT = "SERVICE_SILENT"
    SERVICE_STATE = "SERVICE_STATE"
    SERVICE_CRITICAL = "SERVICE_CRITICAL"  # une ligne critique du journal du service
    KILL_SWITCH = "KILL_SWITCH"
    ENTRIES_PAUSED = "ENTRIES_PAUSED"
    OFF_COVERAGE = "OFF_COVERAGE"
    ALERT_MEMORY_LOST = "ALERT_MEMORY_LOST"
    STOPPED_WITH_POSITIONS = "STOPPED_WITH_POSITIONS"  # arrêt demandé et fini ; ce n'est pas une urgence


class Event(StrEnum):
    OPENED = "OPENED"  # une seconde fois : revenu sur un incident « à revérifier »
    UPDATED = "UPDATED"  # le nombre de cas a changé
    REMINDED = "REMINDED"
    QUIET = "QUIET"  # « ne se répète plus » : ce n'est pas une fin
    TO_CHECK = "TO_CHECK"  # le service a redémarré : ce n'est pas une fin
    CLOSED = "CLOSED"
    SENT = "SENT"
    GROUPED = "GROUPED"
    FAILED = "FAILED"


_STATES: Final = frozenset({Event.OPENED, Event.QUIET, Event.TO_CHECK, Event.CLOSED})


class ChannelName(StrEnum):
    TELEGRAM = "TELEGRAM"
    EMAIL = "EMAIL"


class AlreadyWatchedError(RuntimeError):
    """Un autre chien de garde tient déjà ce journal : chaque message partirait deux fois."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Place:
    """Jusqu'où le journal du service a été lu, et à quoi se reconnaît ce fichier : l'empreinte de son début."""

    offset: int
    head_bytes: int
    head: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Incident:
    incident_id: str
    nature: Nature
    kind: str
    urgent: bool
    state: Event
    last_event: Event
    opened_at: datetime
    line: str | None = None  # nom d'une ligne connue, jamais un nom lu tel quel
    counted: frozenset[str] = frozenset()  # empreintes des positions ou symboles en cours
    most: int = 0  # le plus grand nombre déjà dit
    detail: str | None = None  # dernier état d'un service, en liste fermée

    @property
    def cases(self) -> int:
        return max(1, len(self.counted))


@dataclass(frozen=True, slots=True, kw_only=True)
class Pending:
    """Un message que Telegram n'a pas encore accepté."""

    message_id: str
    nature: Nature
    covers: tuple[str, ...]
    urgent: bool
    parts: tuple[str, ...]
    attempts: int = 0
    emailed: bool = False

    def text(self) -> str:
        return "\n".join(self.parts)


def retry_delay_seconds(attempts: int) -> int:
    """Attente après le énième refus : elle grandit, puis reste à dix minutes. Aucun nombre ne fait abandonner."""
    if attempts < 1:
        raise ValueError("au moins un essai")
    return RETRY_DELAYS[min(attempts, len(RETRY_DELAYS)) - 1]


class AlertJournal:
    """Les incidents et les messages en attente, en mémoire et sur le poste. Un seul programme écrit (``held``)."""

    def __init__(self, path: Path, clock: Clock | None = None) -> None:
        self._first = path
        self._clock: Clock = SystemClock() if clock is None else clock
        self._incidents: dict[str, Incident] = {}
        self._pending: dict[str, Pending] = {}
        self._working: set[ChannelName] = set()  # canaux dont le dernier essai a réussi
        self._accepted_at: datetime | None = None
        self._failing_since: datetime | None = None
        self.place: Place | None = None
        self.kept = True
        """Le dernier enregistrement est sur le disque. Faux : l'écran doit dire que rien n'est gardé."""
        self._log_file = self._load()

    # --- lecture ----------------------------------------------------------------------------------------------------

    def incidents(self) -> tuple[Incident, ...]:
        return tuple(self._incidents.values())

    def waiting(self) -> tuple[Pending, ...]:
        return tuple(self._pending.values())

    @property
    def remote_accepted_at(self) -> datetime | None:
        """Dernier message accepté par un canal à distance, quel qu'il soit."""
        return self._accepted_at

    @property
    def remote_failing_since(self) -> datetime | None:
        """Premier échec depuis que rien ne prouve qu'un canal marche. L'échec d'un second canal ne le retarde pas."""
        return self._failing_since

    @contextmanager
    def held(self) -> Iterator[None]:
        lock = file_lock(self._first.with_name(self._first.name + ".watch"), timeout=0)
        try:
            lock.__enter__()
        except LockTimeoutError:
            raise AlreadyWatchedError(self._first.name) from None
        try:
            yield
        finally:
            lock.__exit__(None, None, None)

    # --- incidents ----------------------------------------------------------------------------------------------------

    def open(
        self,
        notice: Notice,
        *,
        incident_id: str | None = None,
        nature: Nature = Nature.SERVICE_CRITICAL,
        line: str | None = None,
        counted: Collection[str] = (),
        detail: str | None = None,
        place: Place | None = None,
    ) -> Incident:
        incident = Incident(
            incident_id=str(uuid7()) if incident_id is None else incident_id,
            nature=nature,
            kind=notice.kind,
            urgent=notice.urgent,
            state=Event.OPENED,
            last_event=Event.OPENED,
            opened_at=self._clock.now(),
            line=line,
            counted=frozenset(counted),
            most=max(1, len(counted)),
            detail=detail,
        )
        self._write([incident], self._told([incident], notice.text), place)
        return incident

    def change(
        self,
        incidents: Sequence[Incident],
        event: Event,
        text: str | None,
        *,
        place: Place | None = None,
        **fields: Any,
    ) -> None:
        """Un même fait sur un ou plusieurs incidents, et un seul message pour tous. ``text`` vide : rien à dire."""
        changed = [
            replace(one, last_event=event, state=event if event in _STATES else one.state, **fields)
            for one in incidents
        ]
        self._write(changed, None if text is None else self._told(changed, text), place)

    def _told(self, incidents: Sequence[Incident], text: str) -> Pending:
        """Le message à envoyer. Celui du même incident, s'il attend encore, est complété et non doublé."""
        covers = tuple(one.incident_id for one in incidents)
        for waiting in self._pending.values():
            if waiting.covers == covers:
                parts = (*waiting.parts, text)
                if len(parts) > _PARTS:
                    parts = (parts[0], *parts[-(_PARTS - 1) :])
                urgent = waiting.urgent or any(one.urgent for one in incidents)
                return replace(waiting, parts=parts, urgent=urgent, emailed=False)
        return Pending(
            message_id=str(uuid7()),
            nature=incidents[0].nature,
            covers=covers,
            urgent=any(one.urgent for one in incidents),
            parts=(text,),
        )

    # --- envois -----------------------------------------------------------------------------------------------------

    def sent(self, messages: Sequence[str], channel: ChannelName, at: datetime) -> None:
        """Un canal a accepté le message. Seul Telegram le sort de la file : il continue après le courriel."""
        self._deliver(messages, channel, Event.GROUPED if len(messages) > 1 else Event.SENT, at)

    def failed(self, messages: Sequence[str], channel: ChannelName, at: datetime) -> None:
        self._deliver(messages, channel, Event.FAILED, at)

    def _deliver(self, messages: Sequence[str], channel: ChannelName, event: Event, at: datetime) -> None:
        body = {"delivery": {"messages": list(messages), "channel": channel.value, "event": event.value}}
        self._apply_and_append(body, at)

    # --- écriture et relecture ----------------------------------------------------------------------------------------

    def _write(self, incidents: Sequence[Incident], message: Pending | None, place: Place | None) -> None:
        self._apply_and_append(
            {
                "incidents": [_incident_body(one) for one in incidents],
                "message": None if message is None else _pending_body(message),
                "place": None if place is None else [place.offset, place.head_bytes, place.head],
            }
        )

    def _apply_and_append(self, body: dict[str, Any], at: datetime | None = None) -> None:
        body["at"] = (at or self._clock.now()).isoformat(timespec="microseconds")
        self._apply(body)  # la mémoire d'abord : un disque plein ne retient pas une alerte
        try:
            self._append(body)
        except (OSError, ChainIntegrityError, ValueError) as error:
            if self.kept:
                _log.error("alert_journal.not_kept", error_type=type(error).__name__)
            self.kept = False
        else:
            self.kept = True

    def _append(self, body: Mapping[str, Any]) -> None:
        self._log_file.append(lambda _: body)

    def _apply(self, body: Mapping[str, Any]) -> None:
        at = datetime.fromisoformat(body["at"])
        if "delivery" in body:
            self._apply_delivery(body["delivery"], at)
            return
        for raw in body["incidents"]:
            one = _incident(raw)
            self._incidents[one.incident_id] = one
        if body["message"] is not None:
            message = _pending(body["message"])
            self._pending[message.message_id] = message
        if body["place"] is not None:
            offset, head_bytes, head = body["place"]
            self.place = Place(offset=offset, head_bytes=head_bytes, head=head)

    def _apply_delivery(self, body: Mapping[str, Any], at: datetime) -> None:
        channel, event = ChannelName(body["channel"]), Event(body["event"])
        if event is Event.FAILED:
            self._working.discard(channel)
            if not self._working and self._failing_since is None:
                self._failing_since = at
        else:
            self._working.add(channel)
            self._accepted_at, self._failing_since = at, None
        for message_id in body["messages"]:
            message = self._pending.get(message_id)
            if message is None:
                continue
            for incident_id in message.covers:
                if (incident := self._incidents.get(incident_id)) is not None:
                    self._incidents[incident_id] = replace(incident, last_event=event)
            if channel is ChannelName.EMAIL:
                self._pending[message_id] = replace(message, emailed=event is not Event.FAILED)
            elif event is Event.FAILED:
                self._pending[message_id] = replace(message, attempts=message.attempts + 1)
            else:
                del self._pending[message_id]

    def _load(self) -> ChainedLog:
        """Relit le journal. Un fichier abîmé reste tel quel ; le suivant prend sa place, et un incident le dit."""
        damaged = 0
        while True:
            name = self._first.name if damaged == 0 else f"{self._first.stem}-{damaged + 1}{self._first.suffix}"
            log_file = ChainedLog(self._first.with_name(name), lock_timeout=_LOCK_SECONDS)
            try:
                records = log_file.read()
                for record in records:
                    self._apply(record.body)
            except (ChainIntegrityError, KeyError, TypeError, ValueError) as error:
                _log.error("alert_journal.damaged", error_type=type(error).__name__)
                self._forget()
                damaged += 1
                continue
            except OSError as error:
                _log.error("alert_journal.unread", error_type=type(error).__name__)
                self._forget()
                self._log_file = log_file
                self._memory_lost("unread")
                return log_file
            break
        self._log_file = log_file
        if damaged:
            self._memory_lost(str(damaged))
        return log_file

    def _forget(self) -> None:
        for held in (self._incidents, self._pending, self._working):
            held.clear()
        self._accepted_at = self._failing_since = self.place = None

    def _memory_lost(self, which: str) -> None:
        kind = f"alert_memory_lost:{which}"
        if any(one.kind == kind for one in self._incidents.values()):
            return
        text = (
            "ALERTE – Trader IA – Le journal des alertes est illisible. Des incidents plus anciens ont pu ne pas vous "
            "être dits. Regardez l'état du compte à l'écran."
        )
        self.open(Notice(kind=kind, text=text, urgent=True), nature=Nature.ALERT_MEMORY_LOST)


def _incident_body(one: Incident) -> dict[str, Any]:
    return {
        "id": one.incident_id,
        "nature": one.nature.value,
        "kind": one.kind,
        "urgent": one.urgent,
        "state": one.state.value,
        "event": one.last_event.value,
        "opened_at": one.opened_at.isoformat(timespec="microseconds"),
        "line": one.line,
        "counted": sorted(one.counted),
        "most": one.most,
        "detail": one.detail,
    }


def _incident(raw: Mapping[str, Any]) -> Incident:
    return Incident(
        incident_id=raw["id"],
        nature=Nature(raw["nature"]),
        kind=raw["kind"],
        urgent=raw["urgent"],
        state=Event(raw["state"]),
        last_event=Event(raw["event"]),
        opened_at=datetime.fromisoformat(raw["opened_at"]),
        line=raw["line"],
        counted=frozenset(raw["counted"]),
        most=raw["most"],
        detail=raw["detail"],
    )


def _pending_body(one: Pending) -> dict[str, Any]:
    return {
        "id": one.message_id,
        "nature": one.nature.value,
        "covers": list(one.covers),
        "urgent": one.urgent,
        "parts": list(one.parts),
        "attempts": one.attempts,
        "emailed": one.emailed,
    }


def _pending(raw: Mapping[str, Any]) -> Pending:
    return Pending(
        message_id=raw["id"],
        nature=Nature(raw["nature"]),
        covers=tuple(raw["covers"]),
        urgent=raw["urgent"],
        parts=tuple(raw["parts"]),
        attempts=raw["attempts"],
        emailed=raw["emailed"],
    )


# --- la prise en charge -----------------------------------------------------------------------------------------------


class DurableNotifier:
    """Remplit le port ``Notifier``. Il écrit l'incident et rend ``ACCEPTED`` : pris en charge, pas encore envoyé."""

    def __init__(self, journal: AlertJournal, clock: Clock) -> None:
        self._journal, self._clock = journal, clock

    def send(self, notification: Notification) -> DeliveryOutcome:
        if notification.kind is NotificationKind.STATE:
            self._state(notification)
        elif notification.kind is NotificationKind.OFF_COVERAGE:
            self._off_coverage(notification)
        else:
            self._kill_switch(notification)
        return DeliveryOutcome(DeliveryStatus.ACCEPTED, 0, None)

    def _kill_switch(self, notification: Notification) -> None:
        """La clé porte l'instant : le même arrêt ne se dit qu'une fois, un nouvel arrêt se dit toujours."""
        kind = notification.dedup_key
        if any(one.kind == kind for one in self._journal.incidents()):
            return
        stop = notification.level is KillSwitchLevel.CLOSE_ALL_AND_LOCK
        self._journal.open(
            Notice(kind=kind, text=render(notification), urgent=stop),
            nature=Nature.KILL_SWITCH if stop else Nature.ENTRIES_PAUSED,
        )

    def _state(self, notification: Notification) -> None:
        state = notification.state
        if state is None:  # garanti par ``Notification``
            raise RuntimeError("notification incohérente")
        kind, text = f"state:{notification.service}", render(notification)
        current = self._current(kind)
        well = state is ServiceState.OK
        if current is None:
            serious = state in {ServiceState.STOPPED, ServiceState.UNKNOWN}
            opened = self._journal.open(
                Notice(kind=kind, text=text, urgent=serious), nature=Nature.SERVICE_STATE, detail=state.value
            )
            if well:
                self._journal.change([opened], Event.CLOSED, None)
        elif well:
            at = notification.occurred_at.strftime("%Y-%m-%d %H:%M")
            self._journal.change(
                [current],
                Event.CLOSED,
                f"Le service {notification.service} est reparti ({at} UTC).",
                detail=state.value,
            )
        elif current.detail != state.value:
            self._journal.change([current], Event.UPDATED, text, detail=state.value)

    def _off_coverage(self, notification: Notification) -> None:
        kind, text = f"off_coverage:{notification.account_ref}", render(notification)
        current = self._current(kind)
        if notification.episode is OffCoverageEpisode.ENDED:
            if current is None:
                current = self._journal.open(Notice(kind=kind, text=text, urgent=False), nature=Nature.OFF_COVERAGE)
                self._journal.change([current], Event.CLOSED, None)
            else:
                self._journal.change([current], Event.CLOSED, text)
        elif current is None:
            self._journal.open(Notice(kind=kind, text=text, urgent=True), nature=Nature.OFF_COVERAGE)
        elif notification.episode is OffCoverageEpisode.REPEATED:
            self._journal.change([current], Event.REMINDED, text)

    def _current(self, kind: str) -> Incident | None:
        found = [one for one in self._journal.incidents() if one.kind == kind and one.state is not Event.CLOSED]
        return found[-1] if found else None


# --- l'envoi ----------------------------------------------------------------------------------------------------------


class Channel(Protocol):
    """Un canal à distance. Ne lève pas pour une panne : l'issue la décrit.

    ``at`` : horloge monotone, en secondes. ``key`` : ce qui distingue deux messages au même texte ; un nouvel essai du
    même message la garde."""

    def send(self, text: str, *, at: float, key: str) -> DeliveryOutcome: ...


class Dispatcher:
    """Vide le journal vers les canaux. Il porte l'espacement, le regroupement et le secours ; il ne décide de rien
    d'autre. Le temps se compte à l'horloge monotone : l'heure du poste peut reculer."""

    def __init__(
        self,
        journal: AlertJournal,
        *,
        telegram: Channel,
        email: Channel | None = None,
        clock: Clock,
        monotonic: Callable[[], float],
        alone: int = ALONE,
        period: timedelta = PERIOD,
        named: int = NAMED,
    ) -> None:
        self._journal, self._telegram, self._email = journal, telegram, email
        self._clock, self._monotonic = clock, monotonic
        self._named = named
        self._grouping = Grouping(monotonic=monotonic, alone=alone, period=period, named=named)
        self._refused_at: dict[str, float] = {}  # premier refus vu par ce programme
        self._email_refusals = 0
        self._email_not_before = monotonic()  # après un refus : vaut pour tous
        self._email_spaced_until = monotonic()  # après un envoi : une urgence passe devant
        self._email_tries: list[float] = []  # essais de la dernière heure, acceptés ou non

    def run_once(self) -> None:
        for one in self._journal.waiting():
            self._grouping.add(Notice(kind=one.message_id, text=one.text(), urgent=one.urgent))
        while (message := self._grouping.next()) is not None:
            outcome = self._telegram.send(message.text, at=self._monotonic(), key="+".join(message.kinds))
            if outcome.status in {DeliveryStatus.SENT, DeliveryStatus.DUPLICATE}:
                self._journal.sent(message.kinds, ChannelName.TELEGRAM, self._clock.now())
                self._grouping.accepted(message)
                continue
            asked = outcome.retry_after_seconds or 0
            if outcome.status is DeliveryStatus.RATE_LIMITED:  # notre propre limite : pas un échec du canal
                self._grouping.refused(message, max(asked, _BUSY))
                break
            self._journal.failed(message.kinds, ChannelName.TELEGRAM, self._clock.now())
            for kind in message.kinds:
                self._refused_at.setdefault(kind, self._monotonic())
            self._grouping.refused(message, max(asked, retry_delay_seconds(self._attempts(message.kinds))))
            if asked or outcome.reason in _CHANNEL_DOWN:
                for one in self._journal.waiting():  # la panne vaut pour tous, même pas encore essayés
                    self._refused_at.setdefault(one.message_id, self._monotonic())
                break  # le canal entier est en panne : les autres messages attendent le tour suivant
        self._fall_back()

    def _attempts(self, messages: Sequence[str]) -> int:
        return max((one.attempts for one in self._journal.waiting() if one.message_id in messages), default=1)

    def _fall_back(self) -> None:
        """Le courriel prend le relais ; Telegram continue ses essais."""
        now = self._monotonic()
        waiting = self._journal.waiting()
        for gone in self._refused_at.keys() - {one.message_id for one in waiting}:
            del self._refused_at[gone]
        if self._email is None or now < self._email_not_before:
            return
        self._email_tries = [at for at in self._email_tries if now - at < _HOUR]
        late = [one for one in waiting if not one.emailed and self._needs_email(one, now)]
        if now < self._email_spaced_until:
            late = [one for one in late if one.urgent] if len(self._email_tries) < EMAIL_QUICK else []
        late = sorted(late, key=lambda one: not one.urgent)[: self._named]  # les urgences en tête
        if not late:
            return
        ids = [one.message_id for one in late]
        self._email_tries.append(now)
        busy = len(self._email_tries) >= EMAIL_QUICK
        outcome = self._email.send("\n\n".join(one.text() for one in late), at=now, key="+".join(ids))
        if outcome.status in {DeliveryStatus.SENT, DeliveryStatus.DUPLICATE}:
            self._journal.sent(ids, ChannelName.EMAIL, self._clock.now())
            self._email_refusals = 0
            self._email_spaced_until = now + (EMAIL_SPACING_BUSY if busy else EMAIL_SPACING).total_seconds()
            return
        self._email_refusals += 1
        self._journal.failed(ids, ChannelName.EMAIL, self._clock.now())
        wait = max(outcome.retry_after_seconds or 0, retry_delay_seconds(self._email_refusals))
        self._email_not_before = now + (max(wait, EMAIL_SPACING_BUSY.total_seconds()) if busy else wait)

    def _needs_email(self, one: Pending, now: float) -> bool:
        since = self._refused_at.get(one.message_id)
        waited = since is not None and now - since >= EMAIL_AFTER.total_seconds()
        return one.attempts >= EMAIL_AFTER_REFUSALS or waited


__all__ = [
    "EMAIL_AFTER",
    "EMAIL_AFTER_REFUSALS",
    "EMAIL_QUICK",
    "EMAIL_SPACING",
    "EMAIL_SPACING_BUSY",
    "RETRY_DELAYS",
    "AlertJournal",
    "AlreadyWatchedError",
    "Channel",
    "ChannelName",
    "Dispatcher",
    "DurableNotifier",
    "Event",
    "Incident",
    "Nature",
    "Pending",
    "Place",
    "retry_delay_seconds",
]
