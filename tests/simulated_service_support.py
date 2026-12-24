"""Banc du service **simulé** entier : la vraie composition de ``traderia.runtime``, sur une base en mémoire.

Vrais : la composition, le début, la boucle, le jugement, les émetteurs et leur signature, la passerelle, le
répartiteur, le contrôle d'entrée simulé, le carnet des sorties, le registre comptable, le courtier factice et les
journaux chaînés (mandats, audit, arrêt d'urgence).

Fictifs : la base (``MemoryBase``, tables en dictionnaires, sans rôle ni transaction), la file des intentions, le verrou
et le bail, l'horloge et le marché. Les droits et la concurrence se prouvent sur PostgreSQL. Résultat ``SIMULATED``, qui
ne mesure rien.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
from sqlalchemy import Connection, Engine

from tests.factories import NOW
from tests.simulated_outcomes_support import BaseOutcomes
from tests.simulation_support import KEYS, OWNER, OWNER_KEY_ID, session_mandate
from tests.unit.test_compliance_rules import POLICY
from traderia.config.accounts import SimulatedAccountConfig
from traderia.config.simulation_control import load_simulation_control
from traderia.config.simulation_loop import load_simulation_loop
from traderia.config.simulation_market import load_simulation_market
from traderia.config.simulation_service import declared_sessions, load_simulation_service
from traderia.control import exit_issuance, issuance
from traderia.control.exit_book import MemoryExitDutyStore
from traderia.control.kill_switch import initialise_journal
from traderia.control.registry import DocumentRegistry, mandate_registry
from traderia.control.simulation import SimulationScope
from traderia.control_service.simulated_run import SessionState
from traderia.control_service.simulated_session import Session, read_sessions
from traderia.core.contracts import (
    AccountSnapshot,
    AssetClass,
    Bar,
    DealRecord,
    FinancialCycle,
    LedgerEntry,
    ManagementCommand,
    Mandate,
    MandateLedgerState,
    OrderCommand,
    StrategyRef,
    TradeIntent,
    TradingMode,
)
from traderia.core.contracts.enums import (
    Approach,
    CommandStatus,
    CycleKind,
    DataOrigin,
    ManagementAction,
    OrderType,
    Side,
    ValidationStatus,
)
from traderia.core.contracts.market import Timeframe
from traderia.core.ids import uuid7
from traderia.core.ports import TIMEFRAME_SECONDS, Clock, FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.core.signing import seal
from traderia.mt5.dispatch import TRANSITIONS, Command
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.simulation_stop import simulation_journal
from traderia.runtime.simulated_service import RunningSession, SimulatedService, SimulatedSettings, SimulatedWorld
from traderia.runtime.simulated_stores import LeasedAccount, SimulatedStores
from traderia.storage.audit import AuditLog
from traderia.storage.db.backup import IntegrityReport
from traderia.storage.db.budget import LeaseError
from traderia.storage.db.command_journal import (
    CommandJournalError,
    CommandMoveRefusedError,
    CommandState,
    MoveRefusal,
)
from traderia.storage.db.queues import Message
from traderia.storage.db.records import IntentRecords
from traderia.storage.db.service_states import BeatStatus
from traderia.storage.db.simulation_lock import SimulationLockHeldError
from traderia.storage.simulated_quotes import Quote, QuoteSourceError

EURUSD = "EURUSD"
SPREAD = Decimal("0.00010")
PASS = 2  # secondes entre deux passages
ROOT = Path(__file__).resolve().parents[1]


class Market:
    """Marché simulé tenu à la main : une cotation par lecture, un prix, trois pannes."""

    def __init__(self, bid: str = "1.10000") -> None:
        self.bid = Decimal(bid)
        self.is_closed = False  # aucune cotation, et la source le dit
        self.frozen = False  # aucune cotation, alors que le marché est ouvert
        self.broken = False

    def quotes(self, symbol: str, after: datetime, until: datetime) -> tuple[Quote, ...]:
        assert symbol == EURUSD and after <= until
        if self.broken:
            raise QuoteSourceError("trou dans le jeu")
        if self.is_closed or self.frozen:
            return ()
        return ((until, self.bid, self.bid + SPREAD),)

    def closed(self, moment: datetime) -> bool:
        del moment
        return self.is_closed

    def closed_bars(self, symbol: str, timeframe: Timeframe, *, until: datetime, count: int) -> tuple[Bar, ...]:
        step = timedelta(seconds=TIMEFRAME_SECONDS[timeframe])
        last = until.replace(minute=0, second=0, microsecond=0)
        return tuple(
            Bar(
                account_ref="sim-fake",
                symbol=symbol,
                timeframe=timeframe,
                open_time_utc=last - step * (count - index),
                open=Decimal("1.1"),
                high=Decimal("1.1"),
                low=Decimal("1.1"),
                close=Decimal("1.1"),
                tick_volume=1,
                spread_points=10,
                data_origin=DataOrigin.SIMULATED,
            )
            for index in range(count)
        )


@dataclass
class MemoryBase:
    """Tables de DEV-SIM en dictionnaires. Une seule base pour toutes les sessions d'un banc."""

    clock: FixedClock
    intents: dict[UUID, TradeIntent] = field(default_factory=dict)
    commands_: dict[UUID, Command] = field(default_factory=dict)
    states: dict[UUID, CommandState] = field(default_factory=dict)
    history: list[tuple[UUID, CommandStatus, CommandStatus, str]] = field(default_factory=list)
    entries_: dict[tuple[str, str], list[LedgerEntry]] = field(default_factory=dict)
    ledgers: dict[tuple[str, str], list[MandateLedgerState]] = field(default_factory=dict)
    snapshots: list[AccountSnapshot] = field(default_factory=list)
    deals: list[DealRecord] = field(default_factory=list)
    queue: list[Message] = field(default_factory=list)
    acked: list[int] = field(default_factory=list)
    failed: list[tuple[int, str]] = field(default_factory=list)
    beats: list[BeatStatus] = field(default_factory=list)
    leases: set[str] = field(default_factory=set)
    locked_by: object | None = None
    down: bool = False
    """Base injoignable pour le journal des commandes."""

    # --- ContractStore des émetteurs

    def get(self, model: type[Any], **key: Any) -> Any:
        ((_, wanted),) = key.items()
        table: Mapping[UUID, Any] = self.intents if model is TradeIntent else self.commands_
        found = table.get(wanted)
        return found if isinstance(found, model) else None

    def command_using(self, *, intent_id: UUID, connection: object, **decisions: UUID) -> UUID | None:
        del connection
        for command_id, command in self.commands_.items():
            if isinstance(command, OrderCommand) and (
                command.intent_id == intent_id
                or command.risk_decision_id == decisions["risk_decision_id"]
                or command.compliance_decision_id == decisions["compliance_decision_id"]
            ):
                return command_id
        return None

    def put(self, model: Any, *, connection: object = None) -> None:
        del connection
        if isinstance(model, OrderCommand | ManagementCommand):
            self.commands_[model.command_id] = model
            self.states[model.command_id] = CommandState(
                command_id=model.command_id,
                kind="order" if isinstance(model, OrderCommand) else "management",
                account_ref=model.account_ref,
                created_at=model.created_at,
                expires_at=model.expires_at,
                seq=0,
                status=CommandStatus.PENDING,
                reason=None,
                noted_at=None,
                clock_stepped_back=False,
            )
        elif isinstance(model, AccountSnapshot):
            self.snapshots.append(model)
        elif isinstance(model, DealRecord):
            self.deals.append(model)

    def position_closes(
        self, account_ref: str, position_ticket: int, *, connection: object
    ) -> tuple[ManagementCommand, ...]:
        del connection
        return tuple(
            command
            for command in self.commands_.values()
            if isinstance(command, ManagementCommand)
            and (command.account_ref, command.position_ticket) == (account_ref, position_ticket)
            and command.action in {ManagementAction.CLOSE, ManagementAction.PARTIAL_CLOSE}
        )

    @contextmanager
    def begin(self) -> Iterator[object]:
        """Moteur des émetteurs : aucune transaction, donc aucun retour en arrière."""
        yield object()

    # --- commandes et leurs états

    def commands(self, account_ref: str) -> tuple[CommandState, ...]:
        self._reachable()
        return tuple(state for state in self.states.values() if state.account_ref == account_ref)

    def entries(self, account_ref: str) -> tuple[CommandState, ...]:
        return tuple(state for state in self.commands(account_ref) if state.is_entry)

    def states_of(
        self, command_ids: Iterable[UUID], *, connection: Connection | None = None
    ) -> Mapping[UUID, CommandState]:
        del connection
        self._reachable()
        return {command_id: self.states[command_id] for command_id in command_ids if command_id in self.states}

    def _reachable(self) -> None:
        if self.down:
            raise CommandJournalError("base injoignable")

    # --- registre comptable

    def command_owners(self, account_ref: str) -> dict[UUID, str]:
        orders = [c for c in self.commands_.values() if isinstance(c, OrderCommand) and c.account_ref == account_ref]
        return {order.command_id: account_ref for order in orders}

    def mandates(self, account_ref: str) -> frozenset[str]:
        return frozenset(mandate_id for ref, mandate_id in self.entries_ if ref == account_ref)

    def read(self, account_ref: str, mandate_id: str) -> tuple[list[LedgerEntry], MandateLedgerState | None]:
        key = (account_ref, mandate_id)
        states = self.ledgers.get(key, [])
        return list(self.entries_.get(key, [])), states[-1] if states else None

    def write(self, entries: Sequence[LedgerEntry], state: MandateLedgerState, *, after: datetime | None) -> None:
        key = (state.account_ref, state.mandate_id)
        known, states = self.entries_.setdefault(key, []), self.ledgers.setdefault(key, [])
        assert after == (states[-1].as_of if states else None)
        for entry in entries:
            if entry not in known:
                assert entry.prev_hash == (known[-1].hash if known else entry.prev_hash)
                known.append(entry)
        states.append(state)

    # --- relectures du début et de la fin

    def last_state(self, account_ref: str) -> MandateLedgerState | None:
        found = [states[-1] for (ref, _), states in self.ledgers.items() if ref == account_ref and states]
        return found[-1] if found else None

    def register_states(self, account_ref: str, mandate_id: str) -> tuple[MandateLedgerState, ...]:
        return tuple(self.ledgers.get((account_ref, mandate_id), ()))

    def transactions(self, account_ref: str) -> tuple[DealRecord, ...]:
        return tuple(deal for deal in self.deals if deal.account_ref == account_ref)

    def last_snapshot(self, account_ref: str) -> AccountSnapshot | None:
        return next((s for s in reversed(self.snapshots) if s.account_ref == account_ref), None)

    def accounts_with_commands(self) -> frozenset[str]:
        return frozenset(command.account_ref for command in self.commands_.values())

    def names_of_number(self, login: int, server: str) -> frozenset[str]:
        return frozenset(deal.account_ref for deal in self.deals if (deal.login, deal.server) == (login, server))

    def command(self, command_id: UUID) -> Command | None:
        return self.commands_.get(command_id)

    # --- intentions

    def publish(self, intent: TradeIntent) -> None:
        self.intents[intent.intent_id] = intent
        self.queue.append(
            Message(
                message_id=len(self.queue) + 1,
                queue="control.intents",
                dedup_key=str(intent.intent_id),
                body=intent.model_dump(mode="json"),
                attempts=1,
                max_attempts=5,
                claimed_by="",
                lease_until=self.clock.now() + timedelta(seconds=30),
            )
        )

    def intent_history(self, account_ref: str, *, since: datetime, now: datetime) -> IntentRecords:
        found = tuple(
            i
            for i in self.intents.values()
            if i.account_ref == account_ref and (i.created_at >= since or i.expires_at > now)
        )
        used = {c.intent_id for c in self.commands_.values() if isinstance(c, OrderCommand)}
        return IntentRecords(intents=found, commanded=frozenset(i.intent_id for i in found if i.intent_id in used))

    def claim(self, worker: str, *, limit: int = 1) -> list[Message]:
        done = {*self.acked, *(message_id for message_id, _ in self.failed)}
        waiting = [message for message in self.queue if message.message_id not in done]
        return [replace(message, claimed_by=worker) for message in waiting[:limit]]

    def ack(self, message: Message) -> None:
        self.acked.append(message.message_id)

    def fail(self, message: Message, error: str, *, retry_after: timedelta | None = None) -> bool:
        del retry_after
        self.failed.append((message.message_id, error))
        return True

    def beat(self, status: BeatStatus) -> bool:
        self.beats.append(status)
        return True


class MemoryLock:
    """Verrou d'une session : un objet par processus, une base commune."""

    def __init__(self, base: MemoryBase) -> None:
        self._base = base
        self.lost = False

    def take(self) -> None:
        if self._base.locked_by is not None:
            raise SimulationLockHeldError("une session simulée est déjà en cours sur cette base")
        self._base.locked_by = self

    def held(self) -> bool:
        return self._base.locked_by is self and not self.lost

    def release(self) -> None:
        if self._base.locked_by is self:
            self._base.locked_by = None


class MemoryLease:
    def __init__(self, base: MemoryBase, account_ref: str) -> None:
        self._base = base
        self._ref = account_ref
        self.held = False

    def acquire(self) -> None:
        if self._ref in self._base.leases:
            raise LeaseError("terminal tenu par un autre processus")
        self._base.leases.add(self._ref)
        self.held = True

    def heartbeat(self) -> None:
        if not self.held:
            raise LeaseError("bail perdu")

    def release(self) -> None:
        self._base.leases.discard(self._ref)
        self.held = False


class MemoryJournal:
    """Journal des commandes : les mêmes refus que ``tia.move_command`` pour un état changé ou une échéance passée."""

    def __init__(self, base: MemoryBase, lease: MemoryLease) -> None:
        self._base = base
        self._lease = lease

    def status(self, command_id: UUID) -> CommandStatus | None:
        found = self._base.states_of((command_id,)).get(command_id)
        return None if found is None else found.status

    def move(self, command_id: UUID, before: CommandStatus, after: CommandStatus, reason: str) -> None:
        self._base._reachable()
        if not self._lease.held:
            raise CommandMoveRefusedError(MoveRefusal.LEASE_NOT_HELD)
        state, now = self._base.states[command_id], self._base.clock.now()
        if state.status is not before:
            raise CommandMoveRefusedError(MoveRefusal.STATE_CHANGED)
        if after is CommandStatus.SENDING and now >= state.expires_at:
            raise CommandMoveRefusedError(MoveRefusal.EXPIRED)
        self._base.states[command_id] = replace(state, status=after, reason=reason, noted_at=now, seq=state.seq + 1)
        self._base.history.append((command_id, before, after, reason))

    def unsettled(self, account_ref: str) -> Mapping[UUID, CommandStatus | None]:
        open_ones = {CommandStatus.SENDING, CommandStatus.UNKNOWN}
        return {s.command_id: s.status for s in self._base.commands(account_ref) if s.status in open_ones}

    def expire_overdue(self, account_ref: str, now: datetime) -> tuple[UUID, ...]:
        late = [
            s for s in self._base.commands(account_ref) if s.status is CommandStatus.PENDING and s.expires_at <= now
        ]
        for state in late:
            self.move(state.command_id, CommandStatus.PENDING, CommandStatus.EXPIRED, "échéance dépassée")
        return tuple(state.command_id for state in late)

    def last_stop_move(self, account_ref: str, position_ticket: int, excluding: UUID) -> datetime | None:
        del account_ref, position_ticket, excluding
        return None


def clean_report() -> IntegrityReport:
    return IntegrityReport(
        contracts_checked=1, streams_checked=1, ledgers_checked=1, checkpoints_verified=0, problems=()
    )


def memory_scope(broker: object, account: SimulatedAccountConfig) -> SimulationScope:
    return SimulationScope(
        environment=EnvironmentKind.SIMULATION,
        broker_origin=broker.data_origin if type(broker) is FakeBroker else None,
        account=account,
        target_refusals=(),
    )


def fx_mandate(account_ref: str, **over: Any) -> Mandate:
    base: dict[str, Any] = {
        "issued_at": NOW - timedelta(hours=2),
        "valid_from": NOW - timedelta(hours=1),
        "valid_until": NOW + timedelta(days=5),
        "allowed_asset_classes": (AssetClass.FX_MAJOR,),
        "cycle": FinancialCycle(kind=CycleKind.WEEKLY, starts_at=NOW - timedelta(hours=1)),
    }
    return session_mandate(account_ref, **{**base, **over})


class Desk:
    """Un poste DEV-SIM : un dossier d'état, un marché, un propriétaire. ``service()`` est un nouveau processus. La base
    vient de la classe dérivée."""

    registry: DocumentRegistry[Mandate]
    audit: AuditLog

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.clock = FixedClock(NOW)
        self.market = Market()
        self.directory = folder / "state"
        self.directory.mkdir()
        initialise_journal(simulation_journal(self.directory), self.clock)
        calendar = folder / "calendar.yaml"
        calendar.write_text(
            f"declared_at: {(NOW - timedelta(hours=1)).isoformat()}\n"
            f"covered_from: {(NOW - timedelta(days=1)).isoformat()}\n"
            f"covered_until: {(NOW + timedelta(days=5)).isoformat()}\nevents: []\n",
            encoding="utf-8",
        )
        ops = ROOT / "config/ops"
        self.settings = SimulatedSettings(
            service=load_simulation_service(ops / "simulation-service.yaml"),
            loop=load_simulation_loop(ops / "simulation-loop.yaml"),
            control=load_simulation_control(ops / "simulation-control.yaml"),
            market=load_simulation_market(ops / "simulation-market.yaml"),
            policy=POLICY,
            cycles_path=ROOT / "config/control/cycle_calendar.yaml",
            calendar_path=calendar,
            directory=self.directory,
            sessions=declared_sessions(ops / "sessions"),
            public_keys=KEYS,
        )

    def stores(self) -> SimulatedStores:
        raise NotImplementedError

    def store_intent(self, intent: TradeIntent) -> None:
        raise NotImplementedError

    # --- le propriétaire

    def sign(self, account_ref: str, **over: Any) -> None:
        envelope = seal(fx_mandate(account_ref, **over), OWNER, OWNER_KEY_ID, self.clock.now())
        self.registry.register(envelope, KEYS, now=self.clock.now())

    # --- un processus

    def service(self) -> SimulatedService:
        return SimulatedService(self.settings, self.stores(), self.clock, self.world)

    def world(self, clock: Clock) -> SimulatedWorld:
        return SimulatedWorld(
            clock=clock, monotonic=lambda: clock.now().timestamp(), quotes=self.market, bars=self.market
        )

    # --- le producteur

    def intent(self, account_ref: str, **over: Any) -> TradeIntent:
        declared, now = self.settings.service.strategy, self.clock.now()
        fields: dict[str, Any] = {
            "intent_id": uuid7(),
            "created_at": now,
            "expires_at": now + timedelta(seconds=60),
            "account_ref": account_ref,
            "mode": TradingMode.DEMO,
            "symbol": EURUSD,
            "side": Side.BUY,
            "order_type": OrderType.MARKET,
            "stop_loss": self.market.bid - Decimal("0.00100"),
            "take_profit": self.market.bid + Decimal("0.00300"),
            "source": StrategyRef(
                approach=Approach.DETERMINISTIC,
                strategy_id=declared.strategy_id,
                strategy_version=declared.version,
                artifact_sha256=declared.artifact_sha256,
                config_sha256=declared.config_sha256,
                declared_status=ValidationStatus.DRAFT,
                horizon=declared.horizon,
            ),
            "rationale": "essai de bout en bout",
            "data_origin": DataOrigin.SIMULATED,
        }
        fields.update(over)
        return TradeIntent.model_validate(fields)

    def publish(self, account_ref: str, **over: Any) -> TradeIntent:
        wanted = self.intent(account_ref, **over)
        self.store_intent(wanted)
        return wanted

    # --- ce qu'on observe

    def run(self, running: RunningSession, passes: int) -> list[SessionState]:
        states = []
        for _ in range(passes):
            self.clock.advance(PASS)
            states.append(running.step())
        return states

    @property
    def wait_passes(self) -> int:
        """Passages que dure l'attente après une demande d'arrêt, selon le fichier livré."""
        return self.settings.service.stop_wait_seconds // PASS

    def sessions(self) -> tuple[Session, ...]:
        return read_sessions(self.audit.events())


class Bench(Desk):
    """``Desk`` sur une base en mémoire."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        super().__init__(tmp_path)
        self.base = MemoryBase(self.clock)
        self.outcomes = BaseOutcomes(self.base)
        self.exits = MemoryExitDutyStore()
        self.audit = AuditLog(tmp_path / "audit.jsonl", self.clock, actor="control")
        self.registry = mandate_registry(tmp_path / "mandates.jsonl", environment=EnvironmentKind.SIMULATION)
        monkeypatch.setattr(issuance, "ContractStore", lambda engine: engine)
        monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: engine)

    def store_intent(self, intent: TradeIntent) -> None:
        self.base.publish(intent)

    def stores(self) -> SimulatedStores:
        base = self.base

        def account(account_ref: str) -> LeasedAccount:
            lease = MemoryLease(base, account_ref)
            return LeasedAccount(lease=lease, journal=MemoryJournal(base, lease))

        return SimulatedStores(
            issuing=cast(Engine, base),
            lock=MemoryLock(base),
            open_account=account,
            open_scope=memory_scope,
            mandates=self.registry,
            register=base,
            commands=base,
            records=base,
            history=base,
            intents=base,
            outcomes=self.outcomes,
            exits=self.exits,
            execution=base,
            audit=self.audit,
            verify=clean_report,
            hidden_tables=frozenset,
            heartbeats=(base,),
        )

    def statuses(self, account_ref: str) -> list[tuple[str, CommandStatus]]:
        return [(s.kind, s.status) for s in self.base.states.values() if s.account_ref == account_ref]

    def unfinished(self) -> list[UUID]:
        return [s.command_id for s in self.base.states.values() if s.status in TRANSITIONS]


__all__ = ["EURUSD", "PASS", "Bench", "Desk", "Market", "MemoryBase", "MemoryJournal", "MemoryLock", "fx_mandate"]
