"""Carnet des sorties décidées, écrit dans un journal en ajout seul (jalon 1.7.3, partie sorties, lot S1 ; option U).

Une seule sortie due par compte et position. Une seconde raison s'ajoute à la sortie ouverte, sans nouvelle sortie ni
nouvelle commande. Seule une lecture où la position n'est plus là termine la sortie ; une nouvelle décision ensuite
ouvre une nouvelle sortie, que la lecture suivante terminera si la position est partie : une sortie protectrice n'est
jamais refusée.

Chaque changement s'écrit au journal (port ``ExitDutyStore``) avant de changer le carnet : un changement qui ne s'écrit
pas n'a pas lieu. Un carnet relu depuis son journal est donc celui qui l'a écrit. Un journal qui enfreint ces règles
n'est pas relu : sans carnet, ``exits_due`` reste absent et aucune entrée n'est jugée.

**Limites.** Le journal en mémoire ne survit pas au processus. Le journal PostgreSQL (lot S4) attend D11 et un accord
distinct du propriétaire ; la reconstruction au démarrage est le lot S2.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol
from uuid import UUID

from traderia.control.exits import ExitDuty, HeldExit, IssuedExit, PositionsReading
from traderia.core.contracts.enums import ManagementReason


class ExitBookError(ValueError):
    """Changement impossible sur le carnet, ou journal incohérent."""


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
    positions_read_at: datetime  # horloge de la lecture où la position n'était plus là
    at: datetime


type ExitEvent = ExitOpened | ReasonAdded | CommandIssued | ExitDone


class ExitDutyStore(Protocol):
    """Journal des sorties, en ajout seul : relu dans l'ordre d'écriture, à l'identique."""

    def append(self, event: ExitEvent) -> None: ...

    def events(self) -> tuple[ExitEvent, ...]: ...


class MemoryExitDutyStore:
    """Double en mémoire du journal ; ne survit pas au processus."""

    def __init__(self) -> None:
        self._events: list[ExitEvent] = []

    def append(self, event: ExitEvent) -> None:
        self._events.append(event)

    def events(self) -> tuple[ExitEvent, ...]:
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

    @classmethod
    def load(cls, store: ExitDutyStore) -> ExitBook:
        """Carnet relu depuis le journal ; ``ExitBookError`` si le journal enfreint les règles."""
        book = cls(store)
        for event in store.events():
            book._apply(event)
        return book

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

    def done(self, account_ref: str, position_ticket: int, *, positions: PositionsReading, now: datetime) -> None:
        """Termine la sortie sur une lecture complète des positions où la position n'est plus là."""
        if position_ticket in positions.tickets:
            raise ExitBookError("position encore présente dans la lecture : la sortie reste due")
        self._record(
            ExitDone(account_ref=account_ref, position_ticket=position_ticket, positions_read_at=positions.at, at=now)
        )

    def open_duties(self, account_ref: str | None = None) -> tuple[ExitDuty, ...]:
        return tuple(
            e.duty()
            for e in self._exits
            if e.done_at is None and (account_ref is None or e.account_ref == account_ref)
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
        self._check(event)
        self._store.append(event)
        return self._apply(event)

    def _check(self, event: ExitEvent) -> None:
        key = (event.account_ref, event.position_ticket)
        current = self._open.get(key)
        if isinstance(event, ExitOpened | ReasonAdded) and event.reason is ManagementReason.INTENT:
            raise ExitBookError("sortie décidée par une intention : suivi impossible avant l'ADR 0039")
        if isinstance(event, ExitOpened):
            if current is not None:
                raise ExitBookError("une sortie est déjà ouverte sur cette position")
            return
        if current is None:
            raise ExitBookError("aucune sortie ouverte sur cette position")
        if isinstance(event, ReasonAdded) and event.reason in current.reasons:
            raise ExitBookError("raison déjà portée par la sortie")

    def _apply(self, event: ExitEvent) -> _Exit:
        self._check(event)
        key = (event.account_ref, event.position_ticket)
        if isinstance(event, ExitOpened):
            opened = _Exit(account_ref=event.account_ref, position_ticket=event.position_ticket, reasons=[event.reason])
            self._exits.append(opened)
            self._open[key] = opened
            return opened
        current = self._open[key]
        if isinstance(event, ReasonAdded):
            current.reasons.append(event.reason)
        elif isinstance(event, CommandIssued):
            current.commands.append(IssuedExit(command_id=event.command_id, expires_at=event.expires_at))
        else:
            current.done_at = event.positions_read_at
            del self._open[key]
        return current
