"""Monde fictif du service de contrôle : des lectures complètes et cohérentes, que chaque test change ou fait échouer.

Aucun courtier, aucune base. ``World`` tient lieu de tous les ports ; ``MemoryRegister`` suit les règles de
``RegisterPort`` : tout ou rien, réécriture sans effet, conflit refusé.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tests.factories import NOW, intent, mandate
from tests.factories import account as snapshot
from tests.unit.test_compliance_rules import POLICY, FakeBudget, position
from tests.unit.test_risk_engine import FINGERPRINT, SPEC
from tests.unit.test_risk_rules import event, status, tick
from traderia.config.accounts import ExpectedAccounts
from traderia.control.compliance.assemble import IntentHistory
from traderia.control.compliance.instruments import DeclaredInstruments
from traderia.control.compliance.ports import BudgetAvailability
from traderia.control.exits import HeldExit, exits_due
from traderia.control.risk.assemble import (
    CalendarReading,
    ExitsDue,
    IntegrityReading,
    KillSwitchReading,
    MandateReading,
    MarginReading,
    RiskAssemblyLimits,
    SymbolMeasures,
    UnsettledEntries,
)
from traderia.control_service.judge import EntryJudge, JudgeSettings
from traderia.control_service.ports import (
    BrokerFacts,
    ControlFacts,
    RegisterConflictError,
    RegisterFacts,
    RegisterReading,
    RestingOrder,
    RestingOrders,
    SymbolFacts,
)
from traderia.control_service.refresh import RegisterRefresher
from traderia.control_service.register import RegisterKeeper
from traderia.control_service.startup import ServiceAccounts
from traderia.control_service.unsettled import SignedEntry, unsettled_entries
from traderia.core.contracts import (
    DataOrigin,
    DealRecord,
    FinancialCycle,
    KillSwitchLevel,
    KillSwitchState,
    LedgerEntry,
    Mandate,
    MandateLedgerState,
    ServerClockSample,
    Side,
    StrategyHorizon,
    TradeIntent,
)
from traderia.core.contracts.enums import CycleKind, DealEntry, DealKind, DealReason, ExecutionOrigin, TradingMode
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.core.status_journal import VerifiedStatus
from traderia.cycles.deals import AccountKey, opening_entry
from traderia.cycles.schedule import CycleCalendar, cycle_window

A, B, C = "xm-demo-a", "xm-demo-b", "xm-demo-c"
D = Decimal
GOLD, SILVER = "XAUUSD", "XAGUSD"
OPENED = NOW - timedelta(hours=5)  # un lundi : départ du registre et du premier cycle
CALENDAR = CycleCalendar()
KEY = AccountKey(account_ref=A, login=snapshot().login, server=snapshot().server, currency="USD")
LIMITS = RiskAssemblyLimits(
    account_max_age_seconds=15,
    spec_max_age_seconds=60,
    clock_skew_seconds=2,
    ledger_max_age_seconds=15,
    margin_max_age_seconds=30,
    server_clock_max_age_seconds=3600,
    measures_max_age_seconds=86_400,
)
PLENTY = BudgetAvailability(remaining={"system:TRADE": 60}, next_free_at=None)


def weekly(**over: Any) -> FinancialCycle:
    return FinancialCycle(**{"kind": CycleKind.WEEKLY, "starts_at": OPENED, **over})


def signed(**over: Any) -> Mandate:
    base = {"issued_at": OPENED - timedelta(days=2), "valid_from": OPENED - timedelta(days=1), "cycle": weekly()}
    return mandate(**{**base, **over})


def opening(m: Mandate) -> LedgerEntry:
    window = cycle_window(m.cycle, first_start=OPENED, at=OPENED, calendar=CALENDAR)
    assert window is not None
    return opening_entry(mandate=m, account=KEY, window=window, opened_at=OPENED, recorded_at=OPENED)


_tickets = iter(range(9000, 10**9))


def deal(command: UUID | None, **over: Any) -> DealRecord:
    """Entrée de la passerelle ; ``command=None`` : sortie par le stop, exécutée par le courtier."""
    at: datetime = over.pop("at", NOW - timedelta(hours=1))
    entering = command is not None
    base: dict[str, Any] = {
        "record_id": uuid7(),
        "recorded_at": at,
        "account_ref": A,
        "mode": TradingMode.DEMO,
        "login": KEY.login,
        "server": KEY.server,
        "deal_ticket": next(_tickets),
        "position_ticket": 555,
        "kind": DealKind.TRADE,
        "kind_raw": 0,
        "entry": DealEntry.IN if entering else DealEntry.OUT,
        "reason": DealReason.EXPERT if entering else DealReason.SL,
        "reason_raw": 3 if entering else 4,
        "origin": ExecutionOrigin.GATEWAY if entering else ExecutionOrigin.BROKER,
        "command_id": command,
        "symbol": GOLD,
        "side": Side.BUY if entering else Side.SELL,
        "volume_lots": D("0.02"),
        "price": D("4560"),
        "currency": "USD",
        "executed_at": at,
        "time_msc": int(at.timestamp() * 1000),
        "data_origin": DataOrigin.SIMULATED,
    }
    return DealRecord.model_validate({**base, **over})


def resting(**over: Any) -> RestingOrder:
    base = RestingOrder(
        ticket=700, symbol=GOLD, side=Side.BUY, volume_lots=D("0.02"), price=D("4540"), stop_loss=D("4520"), comment=""
    )
    return dataclasses.replace(base, **over)


def measures(symbol: str, **over: Any) -> SymbolMeasures:
    base = SymbolMeasures(
        account_ref=A,
        symbol=symbol,
        data_origin=DataOrigin.SIMULATED,
        measured_at=NOW - timedelta(hours=1),
        cost_per_lot=D(0),
        spread_reference_points=D(20),
    )
    return dataclasses.replace(base, **over)


class WriteError(RuntimeError):
    pass


class MemoryRegister:
    def __init__(self, *entries: LedgerEntry) -> None:
        self.entries: list[LedgerEntry] = list(entries)
        self.states: dict[datetime, MandateLedgerState] = {}
        self.fail = ""  # "before" : rien n'est écrit ; "after" : écrit, réponse perdue
        self.conflicts = 0  # prochaines écritures refusées, comme si un autre écrivain passait chaque fois devant
        self.busy = False  # verrou de la base tenu par un autre : l'attente bornée expire, rien n'est écrit

    def reading(self) -> RegisterReading:
        last = self.states[max(self.states)] if self.states else None
        return RegisterReading(entries=tuple(self.entries), last_state=last)

    def record(self, entries: Sequence[LedgerEntry], state: MandateLedgerState, *, after: datetime | None) -> None:
        if self.fail == "before":
            raise WriteError("compte 12345678")
        if self.busy:
            raise TimeoutError("verrou du compte 12345678 non obtenu")
        if self.conflicts:
            self.conflicts -= 1
            raise RegisterConflictError("un autre écrivain est passé")
        if self.states.get(state.as_of) == state and all(e in self.entries for e in entries):
            return
        if after != max(self.states, default=None):
            raise RegisterConflictError("le dernier état n'est plus celui qui a été lu")
        known = {e.entry_id: e for e in self.entries}
        merged = list(self.entries)
        for entry in entries:
            if entry.entry_id in known:
                if known[entry.entry_id] != entry:
                    raise RegisterConflictError("même identifiant, autre contenu")
                continue
            if entry.prev_hash != merged[-1].hash:
                raise RegisterConflictError("la tête a avancé")
            merged.append(entry)
        if self.states.get(state.as_of, state) != state:
            raise RegisterConflictError("même instant, autre état")
        self.entries, self.states[state.as_of] = merged, state
        if self.fail == "after":
            raise WriteError("réponse perdue")


@dataclass
class World:
    """``over`` remplace des faits ; ``broken`` nomme les lectures qui lèvent ; ``slow`` ajoute des secondes."""

    clock: FixedClock = field(default_factory=lambda: FixedClock(NOW))
    mandate: Mandate = field(default_factory=signed)
    command: UUID = field(default_factory=uuid7)
    deals: tuple[DealRecord, ...] = ()
    account: dict[str, Any] = field(default_factory=dict)  # champs de l'instantané, positions comprises
    orders: tuple[RestingOrder, ...] = ()
    entries: list[SignedEntry] = field(default_factory=list)
    exits: list[HeldExit] = field(default_factory=list)  # sorties décidées, finies ou non (173-Q3)
    over: dict[str, Any] = field(default_factory=dict)
    broken: set[str] = field(default_factory=set)
    slow: dict[str, float] = field(default_factory=dict)
    calls: list[tuple[str, Any]] = field(default_factory=list)
    horizon: StrategyHorizon | None = StrategyHorizon.INTRADAY
    stale_register: RegisterReading | None = None  # lecture dépassée par un autre service

    def __post_init__(self) -> None:
        self.store = MemoryRegister(opening(self.mandate))

    def open(self, **over: Any) -> None:
        """Une position du mandat, vue dans les positions et dans les transactions."""
        held = position(opened_at=NOW - timedelta(hours=1), **over)
        self.account["positions"] = (held,)
        self.deals = (*self.deals, deal(self.command, symbol=held.symbol, commission=D("-0.10")))

    def _called(self, name: str, detail: Any = None) -> None:
        self.calls.append((name, detail))
        self.clock.advance(self.slow.get(name, 0))
        if name in self.broken:
            raise RuntimeError("compte 12345678")

    def _changed[T: BrokerFacts | ControlFacts | RegisterFacts](self, base: T) -> T:
        names = {f.name for f in dataclasses.fields(base)}
        return dataclasses.replace(base, **{k: v for k, v in self.over.items() if k in names})

    # --- ports ------------------------------------------------------------------------------------------------------

    def broker_facts(self, account_ref: str, symbol: str | None, others: frozenset[str]) -> BrokerFacts:
        started = self.account.get("captured_at", self.clock.now())
        base = BrokerFacts(
            resting=RestingOrders(orders=self.orders, started_at=started),
            account=snapshot(**{"captured_at": started, "account_ref": account_ref, **self.account}),
            deals=self.deals,
            symbols={name: self.symbol_facts(name) for name in (GOLD, SILVER)},
            server_clock=ServerClockSample(
                account_ref=account_ref, measured_at_utc=started, server_time_raw=1, offset_seconds=7200
            ),
            other_accounts=tuple(snapshot(account_ref=ref, captured_at=started) for ref in sorted(others)),
        )
        self._called("broker_facts", others)
        return self._changed(base)

    def symbol_facts(self, symbol: str, **over: Any) -> SymbolFacts:
        now = self.clock.now()
        margins = {
            side: MarginReading(account_ref=A, symbol=symbol, side=side, per_lot=D(100), measured_at=now)
            for side in Side
        }
        base = SymbolFacts(
            spec=SPEC.model_copy(update={"symbol": symbol, "captured_at": now}),
            tick=tick(symbol=symbol, time_utc=now - timedelta(seconds=1)),
            margins=margins,
        )
        return dataclasses.replace(base, **over)

    def control_facts(self, i: TradeIntent, symbols: frozenset[str]) -> ControlFacts:
        now = self.clock.now()
        base = ControlFacts(
            mandate=MandateReading(mandate=self.mandate, sha256=FINGERPRINT),
            command_owners={self.command: self.mandate.mandate_id},
            kill_switch=KillSwitchReading(
                account_ref=A, state=KillSwitchState(level=KillSwitchLevel.NONE, since=OPENED), read_at=now
            ),
            integrity=IntegrityReading(allows_new_risk=True, checked_at=now),
            calendar=CalendarReading(captured_at=now, events=(event(),)),
            measures={name: measures(name) for name in (GOLD, SILVER)},
            history=IntentHistory(since=OPENED, intents=(i,), commanded=frozenset()),
        )
        self._called("control_facts", symbols)
        return self._changed(base)

    def register_facts(self, account_ref: str, symbols: frozenset[str]) -> RegisterFacts:
        base = RegisterFacts(
            mandate=self.mandate,
            command_owners={self.command: self.mandate.mandate_id},
            measures={name: measures(name) for name in (GOLD, SILVER)},
            mandate_expired=self.clock.now() >= self.mandate.valid_until,  # dernier signé, même expiré
        )
        self._called("register_facts", symbols)
        return self._changed(base)

    def unsettled_entries(self, account_ref: str, *, as_of: datetime) -> UnsettledEntries | None:
        self._called("unsettled_entries", as_of)
        if "unsettled" in self.over:
            return None
        return unsettled_entries(self.entries, as_of=as_of, read_at=self.clock.now())

    def exits_due(self, account_ref: str, *, as_of: datetime) -> ExitsDue | None:
        self._called("exits_due", as_of)
        if "exits_due" in self.over:
            return None
        return exits_due(self.exits, account_ref, as_of=as_of, read_at=self.clock.now())

    def verified_status(
        self, strategy_id: str, version: str, public_keys: Mapping[str, Ed25519PublicKey]
    ) -> VerifiedStatus:
        self._called("verified_status", (strategy_id, version))
        return status()

    def registered_horizon(self, strategy_id: str, version: str) -> StrategyHorizon | None:
        self._called("registered_horizon", (strategy_id, version))
        return self.horizon

    def register(self, account_ref: str, mandate_id: str) -> RegisterReading:
        self._called("register", (account_ref, mandate_id))
        return self.stale_register or self.store.reading()

    def record(self, entries: Sequence[LedgerEntry], state: MandateLedgerState, *, after: datetime | None) -> None:
        self._called("record", len(entries))
        self.store.record(entries, state, after=after)


def accounts_of(refs: tuple[str, ...]) -> ServiceAccounts:
    return ServiceAccounts(ExpectedAccounts(refs=frozenset(refs), templates=(C,)))


def keeper_of(world: World) -> RegisterKeeper:
    return RegisterKeeper(port=world, clock=world.clock, calendar=CALENDAR, limits=LIMITS)


def refresher_of(
    world: World,
    register: RegisterKeeper | None = None,
    *,
    refs: tuple[str, ...] = (A, B),
    seconds: int = 60,
    environment: EnvironmentKind = EnvironmentKind.SIMULATION,
) -> RegisterRefresher:
    return RegisterRefresher(
        accounts=accounts_of(refs),
        broker=world,
        control=world,
        register=register or keeper_of(world),
        environment=environment,
        rewrite_after_seconds=seconds,
    )


def judge_of(world: World, register: RegisterKeeper | None = None, *, refs: tuple[str, ...] = (A, B)) -> EntryJudge:
    return EntryJudge(
        accounts=accounts_of(refs),
        broker=world,
        control=world,
        statuses=world,
        horizons=world,
        owner_keys={},
        register=register or keeper_of(world),
        budget=FakeBudget(PLENTY),
        clock=world.clock,
        settings=JudgeSettings(environment=EnvironmentKind.SIMULATION, policy=POLICY),
        instruments=DeclaredInstruments({ref: {GOLD: "metal:XAU/USD", SILVER: "metal:XAG/USD"} for ref in refs}),
    )


def entry_intent(world: World, **over: Any) -> TradeIntent:
    now = world.clock.now()
    return intent(**{"created_at": now, "expires_at": now + timedelta(seconds=60), **over})
