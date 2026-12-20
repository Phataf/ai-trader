"""Carnet des sorties décidées, écrit dans un journal en ajout seul (jalon 1.7.3, partie sorties, lot S1 ; option U).

Une seule sortie due par compte et position. Une seconde raison s'ajoute à la sortie ouverte, sans nouvelle sortie ni
nouvelle commande. Seule une preuve d'absence en deux lectures (``traderia.control.absence.GoneProof`` : deux
lectures distinctes sans la position, à 10 s au moins sur les deux horloges) termine la sortie ; une nouvelle décision
ensuite ouvre une nouvelle sortie, que les lectures suivantes termineront si la position est partie : une sortie
protectrice n'est jamais refusée.

Chaque changement s'écrit au journal (port ``ExitDutyStore``) avant de changer le carnet : un changement qui ne s'écrit
pas n'a pas lieu. Un carnet relu depuis son journal est donc celui qui l'a écrit. Un journal qui enfreint ces règles
n'est pas relu : sans carnet, ``exits_due`` reste absent et aucune entrée n'est jugée.

Une sortie peut s'écrire avant la relecture du journal (S2 : aucune sortie n'est retenue par l'état du carnet). La
relecture fusionne donc une ouverture sur une sortie déjà ouverte : sa raison rejoint la sortie ; une raison déjà portée
ne change rien. L'ordre des raisons d'une sortie peut alors différer entre le carnet en mémoire et la relecture suivante
(un ajout précoce fusionné à la bascule) ; l'ensemble des raisons et des sorties reste le même.

**Limites.** Le journal en mémoire ne survit pas au processus. Le journal PostgreSQL (lot S4) attend D11 et un accord
distinct du propriétaire ; la reconstruction au démarrage est le lot S2.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID

from traderia.control.absence import GoneProof
from traderia.control.exits import ExitDuty, HeldExit, IssuedExit
from traderia.core.contracts.enums import ManagementReason


class ExitBookError(ValueError):
    """Changement impossible sur le carnet, ou journal incohérent."""


class ExitStoreError(RuntimeError):
    """Écriture ou lecture du journal impossible. Toute implémentation du port la lève pour tout échec, et seulement
    elle : l'appelant n'a pas à attraper d'autre erreur."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ExitOpened:
    account_ref: str
    position_ticket: int
    reason: ManagementReason
    at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class ReasonAdded:
    account_ref: str
    position_ticket: int
    reason: ManagementReason
    at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class CommandIssued:
    account_ref: str
    position_ticket: int
    command_id: UUID
    expires_at: datetime
    at: datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class ExitDone:
    account_ref: str
    position_ticket: int
    positions_read_at: datetime  # horloge de la seconde lecture sans la position, celle qui prouve l'absence
    first_reading_id: UUID
    second_reading_id: UUID
    at: datetime


type ExitEvent = ExitOpened | ReasonAdded | CommandIssued | ExitDone


class ExitDutyStore(Protocol):
    """Journal des sorties, en ajout seul : relu dans l'ordre d'écriture, à l'identique.

    Chaque ajout reçoit un numéro, à partir de 1, strictement croissant dans l'ordre où les ajouts deviennent lisibles :
    ``read_after(n)`` rend exactement ce qui suit ``n``. **Contrainte pour une base (lot S4)** : un compteur
    auto-incrémenté ne suffit pas, car deux transactions peuvent valider hors de l'ordre de leurs numéros, et une
    relecture « après n » manquerait un numéro validé plus tard ; les ajouts se sérialisent (verrou court sur
    l'insertion)."""

    def append(self, event: ExitEvent) -> int: ...

    def read_after(self, after: int) -> tuple[tuple[int, ExitEvent], ...]: ...

    def events(self) -> tuple[ExitEvent, ...]: ...


class MemoryExitDutyStore:
    """Double en mémoire du journal ; ne survit pas au processus. Numérote sous son propre verrou."""

    def __init__(self) -> None:
        self._events: list[ExitEvent] = []
        self._lock = threading.Lock()

    def append(self, event: ExitEvent) -> int:
        with self._lock:
            self._events.append(event)
            return len(self._events)

    def read_after(self, after: int) -> tuple[tuple[int, ExitEvent], ...]:
        with self._lock:
            return tuple(enumerate(self._events[after:], start=after + 1))

    def events(self) -> tuple[ExitEvent, ...]:
        with self._lock:
            return tuple(self._events)


@dataclass(slots=True)
class _Exit:
    account_ref: str
    position_ticket: int
    reasons: list[ManagementReason]
    commands: list[IssuedExit] = field(default_factory=list)
    done_at: datetime | None = None

    def duty(self) -> ExitDuty:
        return ExitDuty(
            account_ref=self.account_ref,
            position_ticket=self.position_ticket,
            reason=self.reasons[0],
            commands=tuple(self.commands),
        )

    def held(self) -> HeldExit:
        return HeldExit(duty=self.duty(), done_at=self.done_at)


type _Key = tuple[str, int]


class ExitBook:
    def __init__(self, store: ExitDutyStore) -> None:
        self._store = store
        self._exits: list[_Exit] = []  # dans l'ordre d'ouverture
        self._open: dict[_Key, _Exit] = {}
        self._last_read = 0

    @classmethod
    def load(cls, store: ExitDutyStore) -> ExitBook:
        """Carnet relu depuis le journal ; ``ExitBookError`` si le journal enfreint les règles."""
        book = cls(store)
        book.read_journal()
        return book

    @property
    def last_read(self) -> int:
        """Numéro du dernier ajout relu ; 0 avant toute relecture."""
        return self._last_read

    def read_journal(self) -> None:
        """Rattrapage : relit tout, puis les queues écrites entre-temps, jusqu'à une queue vide."""
        while tail := self._store.read_after(self._last_read):
            for number, event in tail:
                self._apply(event, replay=True)
                self._last_read = number

    def merge(self, event: ExitEvent) -> None:
        """Applique, sans l'écrire, un ajout déjà écrit au journal mais pas relu (bascule de S2)."""
        self._apply(event, replay=True)

    def decide(self, account_ref: str, position_ticket: int, reason: ManagementReason, *, now: datetime) -> ExitDuty:
        """Ouvre la sortie de la position, ou y ajoute la raison ; la même raison deux fois n'écrit rien."""
        current = self._open.get((account_ref, position_ticket))
        if current is not None and reason in current.reasons:
            return current.duty()
        event: ExitEvent
        if current is None:
            event = ExitOpened(account_ref=account_ref, position_ticket=position_ticket, reason=reason, at=now)
        else:
            event = ReasonAdded(account_ref=account_ref, position_ticket=position_ticket, reason=reason, at=now)
        return self._record(event).duty()

    def issued(self, account_ref: str, position_ticket: int, command: IssuedExit, *, now: datetime) -> ExitDuty:
        event = CommandIssued(
            account_ref=account_ref,
            position_ticket=position_ticket,
            command_id=command.command_id,
            expires_at=command.expires_at,
            at=now,
        )
        return self._record(event).duty()

    def done(self, account_ref: str, position_ticket: int, *, gone: GoneProof, now: datetime) -> None:
        """Termine la sortie sur une preuve d'absence en deux lectures ; une lecture seule ne la termine jamais."""
        if gone.position_ticket != position_ticket:
            raise ExitBookError("preuve d'absence d'une autre position : la sortie reste due")
        self._record(
            ExitDone(
                account_ref=account_ref,
                position_ticket=position_ticket,
                positions_read_at=gone.read_at,
                first_reading_id=gone.first_reading_id,
                second_reading_id=gone.second_reading_id,
                at=now,
            )
        )

    def open_duties(self, account_ref: str | None = None) -> tuple[ExitDuty, ...]:
        return tuple(
            e.duty() for e in self._exits if e.done_at is None and (account_ref is None or e.account_ref == account_ref)
        )

    def held(self) -> tuple[HeldExit, ...]:
        """Sorties ouvertes et terminées, pour ``exits_due``."""
        return tuple(e.held() for e in self._exits)

    def reasons(self, account_ref: str, position_ticket: int) -> tuple[ManagementReason, ...]:
        current = self._open.get((account_ref, position_ticket))
        if current is None:
            raise ExitBookError("aucune sortie ouverte sur cette position")
        return tuple(current.reasons)

    def _record(self, event: ExitEvent) -> _Exit:
        """Vérifie, écrit au journal, puis change le carnet : une écriture qui échoue ne change rien."""
        self._check(event, replay=False)
        self._store.append(event)
        return self._apply(event, replay=False)

    def _check(self, event: ExitEvent, *, replay: bool) -> None:
        """À la relecture, une ouverture sur une sortie ouverte et une raison en double se fusionnent ; en écriture,
        elles ne se produisent pas."""
        key = (event.account_ref, event.position_ticket)
        current = self._open.get(key)
        if isinstance(event, ExitOpened | ReasonAdded) and event.reason is ManagementReason.INTENT:
            raise ExitBookError("sortie décidée par une intention : suivi impossible avant l'ADR 0039")
        if isinstance(event, ExitOpened):
            if current is not None and not replay:
                raise ExitBookError("une sortie est déjà ouverte sur cette position")
            return
        if current is None:
            raise ExitBookError("aucune sortie ouverte sur cette position")
        if isinstance(event, ReasonAdded) and event.reason in current.reasons and not replay:
            raise ExitBookError("raison déjà portée par la sortie")

    def _apply(self, event: ExitEvent, *, replay: bool) -> _Exit:
        self._check(event, replay=replay)
        key = (event.account_ref, event.position_ticket)
        current = self._open.get(key)
        if isinstance(event, ExitOpened) and current is None:
            opened = _Exit(account_ref=event.account_ref, position_ticket=event.position_ticket, reasons=[event.reason])
            self._exits.append(opened)
            self._open[key] = opened
            return opened
        if current is None:  # exclu par _check
            raise ExitBookError("aucune sortie ouverte sur cette position")
        if isinstance(event, ExitOpened | ReasonAdded):
            if event.reason not in current.reasons:
                current.reasons.append(event.reason)
        elif isinstance(event, CommandIssued):
            current.commands.append(IssuedExit(command_id=event.command_id, expires_at=event.expires_at))
        else:
            current.done_at = event.positions_read_at
            del self._open[key]
        return current
