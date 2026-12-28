"""Ce que le service **simulé** lit et écrit en base, réuni en un seul objet (ADR 0044).

La composition ne connaît que ces ports. ``pg_stores`` les remplit sur DEV-SIM, avec deux moteurs vérifiés : ``control``
sous ``tia_control`` et ``execution`` sous ``tia_exec``. Chaque écriture part sous le rôle que la base autorise pour
elle : mandats, registre, décisions, commandes, carnet des sorties et audit sous le premier ; journal des commandes,
bail, photographies et transactions sous le second.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from functools import partial
from typing import Final, Protocol
from uuid import UUID

from sqlalchemy import Connection, Engine

from traderia.config.accounts import SimulatedAccountConfig
from traderia.control.entry_proofs import OutcomeStore
from traderia.control.exit_book import ExitDutyStore
from traderia.control.exit_store_pg import PgExitDutyStore
from traderia.control.position_origin import SignedEntry
from traderia.control.registry import LastSigned, RegistryEntry, mandate_registry
from traderia.control.simulation import SimulationScope
from traderia.core.contracts import (
    AccountSnapshot,
    DealRecord,
    LedgerEntry,
    ManagementCommand,
    Mandate,
    MandateLedgerState,
    OrderCommand,
)
from traderia.core.contracts.enums import ClockCheck
from traderia.core.ids import uuid7
from traderia.core.ports import Clock
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.gateway import AccountJournal
from traderia.mt5.outcome_reports import EntryJournal
from traderia.storage.audit import AuditLog
from traderia.storage.db.backup import IntegrityReport, verify_database
from traderia.storage.db.budget import ConnectorLease
from traderia.storage.db.command_journal import (
    CommandState,
    PgCommandJournal,
    PgCommandStates,
    load_command_journal_settings,
)
from traderia.storage.db.entry_outcomes import PgEntryOutcomes
from traderia.storage.db.queues import PgQueue
from traderia.storage.db.records import ContractStore
from traderia.storage.db.register import PgRegisterStore
from traderia.storage.db.service_states import BeatStatus, ServiceHeartbeat
from traderia.storage.db.settings import DatabaseSettings
from traderia.storage.db.signed_entries import PgSignedEntries
from traderia.storage.db.simulation_lock import SimulationLock
from traderia.storage.db.simulation_records import SimulationRecords
from traderia.storage.db.streams import SERVICE_RETRIES, PgChainedStream
from traderia.storage.db.visibility import hidden_contract_tables

from .control_facts import IntentRecordsSource
from .entry_sending import IntentQueue
from .simulated_scope import open_simulation
from .simulated_snapshot import SnapshotStore

CONTROL_ROLE: Final = "tia_control"
EXECUTION_ROLE: Final = "tia_exec"
INTENT_QUEUE: Final = "control.intents"


class SessionLock(Protocol):
    def take(self) -> None: ...

    def held(self) -> bool: ...

    def release(self) -> None: ...


class AccountLease(Protocol):
    def acquire(self) -> object: ...

    def heartbeat(self) -> None: ...

    def release(self) -> None: ...


class ServiceJournal(AccountJournal, Protocol):
    def last_stop_move(self, account_ref: str, position_ticket: int, excluding: UUID) -> datetime | None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class LeasedAccount:
    """Le journal refuse toute écriture tant que le bail n'est pas pris."""

    lease: AccountLease
    journal: ServiceJournal
    entries: EntryJournal | None = None
    """Le même journal, quand il garde le numéro d'ordre avec l'issue d'une entrée ; ``pg_stores`` le donne."""


class CommandBase(Protocol):
    def entries(self, account_ref: str) -> tuple[CommandState, ...]: ...

    def commands(self, account_ref: str) -> tuple[CommandState, ...]: ...

    def states_of(
        self, command_ids: Iterable[UUID], *, connection: Connection | None = None
    ) -> Mapping[UUID, CommandState]: ...


class SessionMandates(Protocol):
    def entries(self) -> list[RegistryEntry[Mandate]]: ...

    def latest(self, doc_id: str) -> RegistryEntry[Mandate] | None: ...

    def in_force_entries(self, now: datetime) -> list[RegistryEntry[Mandate]]: ...

    def last_signed_entries(self, now: datetime) -> list[LastSigned[Mandate]]: ...


class RegisterBase(Protocol):
    def command_owners(self, account_ref: str) -> dict[UUID, str]: ...

    def mandates(self, account_ref: str) -> frozenset[str]: ...

    def read(self, account_ref: str, mandate_id: str) -> tuple[list[LedgerEntry], MandateLedgerState | None]: ...

    def write(self, entries: Sequence[LedgerEntry], state: MandateLedgerState, *, after: datetime | None) -> None: ...


class SessionRecords(Protocol):
    def last_state(self, account_ref: str) -> MandateLedgerState | None: ...

    def register_states(self, account_ref: str, mandate_id: str) -> tuple[MandateLedgerState, ...]: ...

    def transactions(self, account_ref: str) -> tuple[DealRecord, ...]: ...

    def last_snapshot(self, account_ref: str) -> AccountSnapshot | None: ...

    def accounts_with_commands(self) -> frozenset[str]: ...

    def names_of_number(self, login: int, server: str) -> frozenset[str]: ...

    def command(self, command_id: UUID) -> OrderCommand | ManagementCommand | None: ...


class Heartbeat(Protocol):
    def beat(self, status: BeatStatus) -> bool: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class SimulatedStores:
    issuing: Engine
    """Moteur remis aux deux émetteurs : décisions et commandes s'écrivent dans une même transaction."""
    lock: SessionLock
    open_account: Callable[[str], LeasedAccount]
    open_scope: Callable[[object, SimulatedAccountConfig], SimulationScope]
    mandates: SessionMandates
    register: RegisterBase
    commands: CommandBase
    records: SessionRecords
    history: IntentRecordsSource
    intents: IntentQueue
    outcomes: OutcomeStore
    """Issue de chaque intention d'entrée, avec l'audit qui la prouve."""
    exits: ExitDutyStore
    execution: SnapshotStore
    audit: AuditLog
    verify: Callable[[], IntegrityReport]
    hidden_tables: Callable[[], frozenset[str]]
    heartbeats: tuple[Heartbeat, ...]
    entries: Callable[[str], Sequence[SignedEntry]] | None = None
    """Entrées signées d'un compte et leurs numéros d'ordre (``runtime.position_origins``) ; ``pg_stores`` le donne."""


def _leased(engine: Engine, clock: Clock, account_ref: str) -> LeasedAccount:
    """Un terminal fictif par compte : la base lie un terminal à un seul compte, pour toujours."""
    lease = ConnectorLease(engine, terminal_ref=account_ref, account_ref=account_ref, process_id=uuid7())
    journal = PgCommandJournal(
        lease, clock=clock, settings=load_command_journal_settings(), clock_check=ClockCheck.UNQUALIFIED
    )
    return LeasedAccount(lease=lease, journal=journal, entries=journal)


def _scope(
    control: Engine, settings: DatabaseSettings, broker: object, account: SimulatedAccountConfig
) -> SimulationScope:
    return open_simulation(control, settings, CONTROL_ROLE, broker=broker, account=account)


def pg_stores(control: Engine, execution: Engine, settings: DatabaseSettings, clock: Clock) -> SimulatedStores:
    contracts = ContractStore(control)
    return SimulatedStores(
        issuing=control,
        lock=SimulationLock(control),
        open_account=partial(_leased, execution, clock),
        open_scope=partial(_scope, control, settings),
        mandates=mandate_registry(
            PgChainedStream(control, "document_registry", "control.mandates"), environment=EnvironmentKind.SIMULATION
        ),
        register=PgRegisterStore(control),
        commands=PgCommandStates(control),
        records=SimulationRecords(control),
        history=contracts,
        intents=PgQueue(control, INTENT_QUEUE, clock),
        outcomes=PgEntryOutcomes(control),
        exits=PgExitDutyStore(control),
        execution=ContractStore(execution),
        entries=PgSignedEntries(control),
        audit=AuditLog(
            PgChainedStream(control, "audit_events", "services.audit", retries=SERVICE_RETRIES), clock, actor="control"
        ),
        verify=partial(verify_database, control),
        hidden_tables=partial(hidden_contract_tables, control),
        heartbeats=(ServiceHeartbeat(control), ServiceHeartbeat(execution)),
    )


__all__ = [
    "CONTROL_ROLE",
    "EXECUTION_ROLE",
    "INTENT_QUEUE",
    "AccountLease",
    "CommandBase",
    "Heartbeat",
    "LeasedAccount",
    "RegisterBase",
    "ServiceJournal",
    "SessionLock",
    "SessionMandates",
    "SessionRecords",
    "SimulatedStores",
    "pg_stores",
]
