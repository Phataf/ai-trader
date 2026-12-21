"""Double en mémoire du journal durable des commandes : ce que ``tia.move_command`` fait de l'état d'une commande, avec
des coupures programmées. Tout est ``SIMULATED`` ; ce double ne prouve rien de PostgreSQL (tests d'intégration)."""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import psycopg
from sqlalchemy import Engine
from sqlalchemy.exc import DBAPIError, OperationalError

from tests.factories import NOW
from traderia.core.contracts import ManagementCommand, OrderCommand
from traderia.core.contracts.enums import ClockCheck, CommandStatus
from traderia.core.ports import Clock, FixedClock
from traderia.storage.db import roles as r
from traderia.storage.db.budget import ConnectorLease
from traderia.storage.db.command_journal import CommandJournalSettings, MoveRefusal, PgCommandJournal

A = "xm-demo-a"
Command = OrderCommand | ManagementCommand
SETTINGS = CommandJournalSettings(
    move_attempts=3,
    clock_gap_finding_seconds=2,
    clock_gap_warning_period_seconds=60,
    expiry_sweep_period_seconds=10,
)


class Fault(StrEnum):
    """Ce qui arrive à un appel de la fonction, et ce que l'appelant en apprend."""

    NONE = "écrit, réponse reçue"
    LOST_BEFORE = "liaison perdue, rien d'écrit"
    LOST_AFTER = "écrit, réponse perdue"
    LEASE_STALE = "refus : battement du bail périmé"
    LEASE_NOT_HELD = "refus : bail non détenu"


def lost() -> DBAPIError:
    """Liaison perdue, telle que le pilote la signale."""
    return OperationalError("SELECT", {}, psycopg.OperationalError("connexion perdue"), connection_invalidated=True)


def server_error(sqlstate: str) -> DBAPIError:
    """Erreur rendue par le serveur : la transaction est annulée, de façon certaine."""
    error = psycopg.errors.lookup(sqlstate)() if not sqlstate.startswith("TJ") else psycopg.DatabaseError()
    error.sqlstate = sqlstate
    kind = OperationalError if isinstance(error, psycopg.OperationalError) else DBAPIError
    return kind("SELECT", {}, error)


def refused(refusal: MoveRefusal) -> DBAPIError:
    return server_error(r.COMMAND_JOURNAL_REFUSALS[refusal.value])


@dataclass(frozen=True, slots=True)
class Written:
    command_id: UUID
    after: CommandStatus
    seq: int


class JournalBase:
    """Une base réduite aux états des commandes. ``calls`` garde les paramètres de chaque appel, dans l'ordre."""

    def __init__(
        self,
        states: dict[UUID, CommandStatus],
        faults: Sequence[Fault | DBAPIError] = (),
        *,
        clock: Clock | None = None,
        recorded: Callable[[], datetime] | None = None,
    ) -> None:
        self.states = states
        self.faults = list(faults)
        self.calls: list[Mapping[str, Any]] = []
        self.statements: list[str] = []
        self.moves: list[tuple[CommandStatus, CommandStatus]] = []
        self.commands: dict[UUID, Command] = {}  # commandes que la vue décrit
        self.damaged: set[UUID] = set()  # suites abîmées
        self._written: dict[UUID, Written] = {}
        self._recorded = recorded or (clock or FixedClock(NOW)).now
        self._lose_commit = False

    @property
    def engine(self) -> Engine:
        return cast(Engine, self)

    @contextmanager
    def begin(self) -> Iterator[JournalBase]:
        yield self
        self._commit()

    @contextmanager
    def connect(self) -> Iterator[JournalBase]:
        yield self

    def _commit(self) -> None:
        if self._lose_commit:
            self._lose_commit = False
            raise lost()

    def execute(self, statement: object, parameters: Mapping[str, Any] | None = None) -> Any:
        sql = str(statement)
        self.statements.append(sql)
        if "tia.move_command(" not in sql:
            rows = self._view(parameters or {}) if "tia.command_states" in sql else []
            return SimpleNamespace(all=lambda: rows, one_or_none=lambda: rows[0] if rows else None)
        assert parameters is not None
        self.calls.append(dict(parameters))
        fault = self.faults.pop(0) if self.faults else Fault.NONE
        if isinstance(fault, DBAPIError):
            raise fault
        if fault is Fault.LOST_BEFORE:
            raise lost()
        if fault in (Fault.LEASE_STALE, Fault.LEASE_NOT_HELD):
            raise refused(MoveRefusal[fault.name])
        written = self._move(parameters)
        self._lose_commit = fault is Fault.LOST_AFTER
        row = SimpleNamespace(moved_seq=written.seq, moved_recorded_at=self._recorded())
        return SimpleNamespace(one=lambda: row)

    def _view(self, parameters: Mapping[str, Any]) -> list[SimpleNamespace]:
        """Lignes de ``tia.command_states`` pour les commandes nommées, ou pour toutes si la lecture n'en nomme pas."""
        wanted = parameters.get("command_ids")
        return [
            SimpleNamespace(
                command_id=command.command_id,
                kind="order" if isinstance(command, OrderCommand) else "management",
                account_ref=command.account_ref,
                created_at=command.created_at,
                expires_at=command.expires_at,
                seq=0 if self.states[command.command_id] is CommandStatus.PENDING else 1,
                status=self.states[command.command_id].value,
                reason=None,
                noted_at=None,
                clock_stepped_back=False,
                intact=command.command_id not in self.damaged,
            )
            for command in self.commands.values()
            if wanted is None or command.command_id in wanted
        ]

    def _move(self, parameters: Mapping[str, Any]) -> Written:
        transition, command = parameters["transition_id"], parameters["command_id"]
        before, after = CommandStatus(parameters["before"]), CommandStatus(parameters["after"])
        if transition in self._written:
            return self._written[transition]
        if self.states.get(command) is not before:
            raise refused(MoveRefusal.STATE_CHANGED)
        self.states[command] = after
        self.moves.append((before, after))
        self._written[transition] = Written(command, after, len(self.moves))
        return self._written[transition]


def lease(base: JournalBase, *, generation: int = 4) -> ConnectorLease:
    return ConnectorLease(base.engine, "term-a", A, uuid4(), generation=generation)


def journal(
    base: JournalBase, *, clock: Clock | None = None, clock_check: ClockCheck = ClockCheck.UNQUALIFIED
) -> PgCommandJournal:
    return PgCommandJournal(lease(base), clock=clock or FixedClock(NOW), settings=SETTINGS, clock_check=clock_check)


class SteppingClock:
    """Horloge dont chaque lecture avance d'un pas : le début et la fin d'un appel diffèrent."""

    def __init__(self, start: datetime, step: timedelta) -> None:
        self._now, self._step = start - step, step

    def now(self) -> datetime:
        self._now += self._step
        return self._now
