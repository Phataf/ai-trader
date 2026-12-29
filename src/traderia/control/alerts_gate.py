"""Aucune entrée XM sans preuve que les alertes marchent (ADR 0058, question 7). Une sortie ne passe jamais par ici.

Le propriétaire a accepté trois limites : une surveillance de moins de deux minutes, un message accepté par Telegram
depuis moins de treize heures, et moins de dix minutes depuis que Telegram refuse les messages, même si le courriel de
secours marche. Deux contrôles s'y ajoutent, qui ne font que fermer plus d'entrées : le fichier parle bien de ce compte,
l'horloge du poste n'a pas reculé.

**Les âges.** L'heure du poste peut reculer : un vieux fichier paraîtrait neuf. Chaque heure du fichier vieillit donc
aussi sur l'horloge sans recul, depuis la première lecture où elle a été vue ; le plus grand des deux âges compte. Un
recul constaté entre deux lectures ferme les entrées jusqu'à un relevé écrit depuis. Un recul survenu avant la première
lecture ne se voit pas, sauf si une heure du fichier tombe dans le futur. Une heure restée dans le futur ferme les
entrées, même après un relevé neuf, jusqu'à ce qu'elle soit remplacée ou rattrapée.

Une heure déjà vue garde son âge si elle quitte le fichier puis revient. Une heure vue pour la première fois, ou revenue
après avoir été remplacée par une autre, n'a que l'heure du poste pour âge. L'horloge sans recul compte aussi la veille
du poste (Windows, Python 3.13).

Sans entrée ni sortie : l'appelant lit le fichier (``traderia.notify.alerts_file``), donne les deux horloges et garde
l'état rendu. « Accepté » par un canal ne veut pas dire « lu » par le propriétaire.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Final

from traderia.core.contracts.enums import DataOrigin

WATCH_LIMIT: Final = timedelta(minutes=2)
REMOTE_LIMIT: Final = timedelta(hours=13)
FAILING_LIMIT: Final = timedelta(minutes=10)  # Telegram refuse les messages
CLOCK_MARGIN: Final = timedelta(seconds=2)
_NO_AGE: Final = timedelta(0)


class AlertsReason(StrEnum):
    FILE_MISSING = "ALERTS_FILE_MISSING"
    FILE_UNREADABLE = "ALERTS_FILE_UNREADABLE"
    OTHER_ACCOUNT = "ALERTS_OTHER_ACCOUNT"
    CLOCK = "ALERTS_CLOCK"
    WATCH_STALE = "ALERTS_WATCH_STALE"
    NEVER_ACCEPTED = "ALERTS_NEVER_ACCEPTED"
    REMOTE_STALE = "ALERTS_REMOTE_STALE"
    REMOTE_FAILING = "ALERTS_REMOTE_FAILING"


class AlertsAbsent(StrEnum):
    MISSING = "MISSING"
    UNREADABLE = "UNREADABLE"


@dataclass(frozen=True, slots=True, kw_only=True)
class AlertsFacts:
    """Ce que dit le fichier, en UTC à fuseau explicite."""

    account_ref: str
    data_origin: DataOrigin
    checked_at: datetime
    remote_accepted_at: datetime | None
    remote_failing_since: datetime | None


@dataclass(frozen=True, slots=True)
class _Seen:
    """Une heure du fichier, et son âge à la première lecture où elle a été vue."""

    stamp: datetime
    age: timedelta
    at: float  # horloge sans recul

    def aged(self, now: datetime, monotonic: float) -> timedelta:
        return max(now - self.stamp, self.age + timedelta(seconds=monotonic - self.at))


@dataclass(frozen=True, slots=True, kw_only=True)
class AlertsMemory:
    """Ce qui se garde d'une lecture à la suivante. Neuve au démarrage du service."""

    read_at: datetime | None = None
    read_monotonic: float = 0.0
    checked: _Seen | None = None
    accepted: _Seen | None = None
    failing: _Seen | None = None
    went_back: bool = False
    doubted: datetime | None = None  # relevé en place quand le recul a été vu : un autre doit le remplacer


@dataclass(frozen=True, slots=True, kw_only=True)
class AlertsStep:
    reasons: tuple[AlertsReason, ...]  # vide : les alertes n'empêchent pas une entrée
    memory: AlertsMemory


def alerts_step(
    facts: AlertsFacts | AlertsAbsent,
    memory: AlertsMemory,
    *,
    account_ref: str,
    data_origin: DataOrigin,
    now: datetime,
    monotonic: float,
) -> AlertsStep:
    """À appeler à chaque passage, au jugement d'une entrée, puis juste avant son envoi, avec la dernière lecture finie.

    Un fichier d'un autre compte ne dit rien de celui-ci : il ne change pas la mémoire et ne lève aucun doute."""
    memory = _clocks(memory, now, monotonic)
    if isinstance(facts, AlertsAbsent):
        missing = facts is AlertsAbsent.MISSING
        return AlertsStep(
            reasons=(AlertsReason.FILE_MISSING if missing else AlertsReason.FILE_UNREADABLE,), memory=memory
        )
    if (facts.account_ref, facts.data_origin) != (account_ref, data_origin):
        return AlertsStep(reasons=(AlertsReason.OTHER_ACCOUNT,), memory=memory)
    memory = _remembered(memory, facts, now, monotonic)
    reasons: list[AlertsReason] = []
    stamps = (facts.checked_at, facts.remote_accepted_at, facts.remote_failing_since)
    if memory.went_back or any(stamp is not None and stamp - now > CLOCK_MARGIN for stamp in stamps):
        reasons.append(AlertsReason.CLOCK)
    if _reached(memory.checked, WATCH_LIMIT, now, monotonic):
        reasons.append(AlertsReason.WATCH_STALE)
    if facts.remote_accepted_at is None:  # le fichier décide : la mémoire garde une heure qui n'y est plus
        reasons.append(AlertsReason.NEVER_ACCEPTED)
    elif _reached(memory.accepted, REMOTE_LIMIT, now, monotonic):
        reasons.append(AlertsReason.REMOTE_STALE)
    if facts.remote_failing_since is not None and _reached(memory.failing, FAILING_LIMIT, now, monotonic):
        reasons.append(AlertsReason.REMOTE_FAILING)
    return AlertsStep(reasons=tuple(reasons), memory=memory)


def _clocks(memory: AlertsMemory, now: datetime, monotonic: float) -> AlertsMemory:
    """Entre deux lectures, l'heure du poste doit avancer autant que l'horloge sans recul, à la marge près."""
    went_back, doubted = memory.went_back, memory.doubted
    if memory.read_at is not None:
        expected = timedelta(seconds=monotonic - memory.read_monotonic)
        if expected - (now - memory.read_at) > CLOCK_MARGIN:
            went_back, doubted = True, None  # le doute porte sur le prochain relevé lu
    return replace(memory, read_at=now, read_monotonic=monotonic, went_back=went_back, doubted=doubted)


def _remembered(memory: AlertsMemory, facts: AlertsFacts, now: datetime, monotonic: float) -> AlertsMemory:
    went_back, doubted = memory.went_back, memory.doubted
    if went_back and doubted is None:
        doubted = facts.checked_at
    elif went_back and facts.checked_at != doubted:
        went_back, doubted = False, None
    return replace(
        memory,
        checked=_seen(memory.checked, facts.checked_at, now, monotonic),
        accepted=_seen(memory.accepted, facts.remote_accepted_at, now, monotonic),
        failing=_seen(memory.failing, facts.remote_failing_since, now, monotonic),
        went_back=went_back,
        doubted=doubted,
    )


def _seen(known: _Seen | None, stamp: datetime | None, now: datetime, monotonic: float) -> _Seen | None:
    if stamp is None or (known is not None and known.stamp == stamp):
        return known  # une heure absente ne rajeunit pas en revenant
    return _Seen(stamp, max(now - stamp, _NO_AGE), monotonic)


def _reached(seen: _Seen | None, limit: timedelta, now: datetime, monotonic: float) -> bool:
    return seen is not None and seen.aged(now, monotonic) >= limit


__all__ = [
    "CLOCK_MARGIN",
    "FAILING_LIMIT",
    "REMOTE_LIMIT",
    "WATCH_LIMIT",
    "AlertsAbsent",
    "AlertsFacts",
    "AlertsMemory",
    "AlertsReason",
    "AlertsStep",
    "alerts_step",
]
