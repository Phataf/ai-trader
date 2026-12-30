"""Parcours complet sur le courtier factice : lire, juger, signer, envoyer, relire. Tout est ``SIMULATED``.

Le jugement, les deux moteurs, le registre, la signature, la vérification, la préparation (``prepare_request``) et
l'envoi (``Dispatcher``) sont les vrais. Ne sont fictifs que le courtier et les faits sans source encore (arrêt
d'urgence, calendrier, mesures, statut).

Chaque entrée passe par le vrai contrôle d'entrée (``EntryGate``), sur les fichiers d'un gardien simulé
(``tests.guardian_support.FileGuardian``). **Limite** : tant qu'il est « vivant », ce gardien publie son état juste
avant chaque lecture du contrôle, ce qui tient lieu de « le gardien a écrit dans la dernière seconde ». Aucun test ne
doit y voir une preuve du comportement du vrai gardien MQL5.

Ce banc relie des morceaux que rien ne relie en production : aucun point d'entrée n'émet de commande.
"""

from __future__ import annotations

import dataclasses
import functools
import shutil
import tempfile
import weakref
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path as Folder
from typing import Any
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tests.control_service_support import CALENDAR, LIMITS, PLENTY, A, MemoryRegister, measures
from tests.factories import HMAC_KEY, HMAC_KEY_ID, intent, management, mandate
from tests.fake_broker_support import GOLD, LOGIN, PASSWORD, SERVER, START, account, fx_symbol, gold_symbol
from tests.guardian_support import EA_VERSION, FileGuardian
from tests.modification_support import no_previous_modification
from tests.mt5_support import AuditTrail, demo_config
from tests.unit.test_compliance_rules import POLICY, FakeBudget
from tests.unit.test_risk_engine import FINGERPRINT
from tests.unit.test_risk_rules import event, status
from traderia.config.accounts import ExpectedAccounts
from traderia.control.commands import AccountBinding, CommandSettings, assemble_order_command
from traderia.control.compliance.assemble import IntentHistory
from traderia.control.compliance.instruments import DeclaredInstruments
from traderia.control.exits import (
    CommandReading,
    ExitAdvice,
    ExitDuty,
    ExitStep,
    HeldExit,
    IssuedExit,
    PositionsReading,
    exits_due,
    next_step,
)
from traderia.control.keys import HmacKeyRing
from traderia.control.risk.assemble import (
    CalendarReading,
    ExitsDue,
    IntegrityReading,
    KillSwitchReading,
    MandateReading,
    MarginReading,
    UnsettledEntries,
)
from traderia.control_service.judge import EntryJudge, JudgeSettings
from traderia.control_service.outcomes import Judged, Judgement
from traderia.control_service.ports import (
    BrokerFacts,
    ControlFacts,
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
    DealRecord,
    FinancialCycle,
    GuardianRules,
    KillSwitchLevel,
    KillSwitchState,
    ManagementAction,
    ManagementCommand,
    ManagementReason,
    Mandate,
    MandateLedgerState,
    OrderCommand,
    ServerClockSample,
    Side,
    StrategyHorizon,
    TradeIntent,
    TradingMode,
)
from traderia.core.contracts.enums import CommandStatus, CycleKind
from traderia.core.ids import uuid7
from traderia.core.ports import (
    BrokerOrderType,
    BrokerPort,
    BrokerRequest,
    BrokerTradeResult,
    FixedClock,
    OrderState,
)
from traderia.core.provenance import EnvironmentKind
from traderia.core.status_journal import VerifiedStatus
from traderia.cycles.deals import AccountKey, opening_entry
from traderia.cycles.schedule import cycle_window
from traderia.mt5 import translate
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.command_checks import CommandVerifier
from traderia.mt5.dispatch import Command, Dispatcher
from traderia.mt5.entry_gate import EntryGate
from traderia.mt5.fake_broker import FakeBroker, FakeSymbol
from traderia.mt5.guardian_bridge import GuardianFiles, guardian_config, write_config
from traderia.mt5.prepare import PreparationLimits, Readings, prepare_request
from traderia.mt5.reconcile import OutstandingBook
from traderia.mt5.timestamps import TimestampConvention, TimestampNormalizer

D = Decimal
MAGIC = 101
GUARDIAN_MAGIC = 999  # distinct des numéros des stratégies et de 0, celui des ordres passés à la main
RING = HmacKeyRing(HMAC_KEY_ID, {HMAC_KEY_ID: HMAC_KEY})
OPENED = START - timedelta(hours=1)
CONFIG = demo_config(account_ref=A, secret_ref=f"{A}.password")
PREPARATION = PreparationLimits(
    read_max_age_seconds=3, quote_max_age_seconds=5, spec_max_age_seconds=60, clock_skew_seconds=2
)
COMMISSION = D(5)  # par lot, à l'ouverture comme à la fermeture
TERMINAL_STATES = frozenset(CommandStatus) - {CommandStatus.PENDING, CommandStatus.SENDING, CommandStatus.UNKNOWN}

type Ask = Callable[[Callable[[BrokerPort], Any]], Any]
"""Comment une lecture atteint le terminal : appel direct, ou travail confié au fil du connecteur."""


def path_mandate(**over: Any) -> Mandate:
    base: dict[str, Any] = {
        "issued_at": OPENED - timedelta(days=2),
        "valid_from": OPENED - timedelta(days=1),
        "valid_until": OPENED + timedelta(days=60),
        "cycle": FinancialCycle(kind=CycleKind.WEEKLY, starts_at=OPENED),
    }
    return mandate(**{**base, **over})


class Journal:
    """Journal des états de la passerelle, en mémoire, avec l'heure du connecteur."""

    def __init__(self, clock: FixedClock) -> None:
        self._clock = clock
        self.moves: dict[UUID, CommandReading] = {}

    def add(self, command: Command) -> None:
        self.moves[command.command_id] = CommandReading(status=CommandStatus.PENDING, at=self._clock.now(), reason="")

    def status(self, command_id: UUID) -> CommandStatus | None:
        known = self.moves.get(command_id)
        return None if known is None else known.status

    def move(self, command_id: UUID, before: CommandStatus, after: CommandStatus, reason: str) -> None:
        assert self.moves[command_id].status is before
        self.moves[command_id] = CommandReading(status=after, at=self._clock.now(), reason=reason)


@dataclass
class PathSettings:
    """``account_ref`` : le compte du banc, A par défaut. Un autre compte demande un mandat qui le nomme ; les comptes
    attendus suivent le compte du banc tant qu'on ne les donne pas."""

    mandate: Mandate = dataclasses.field(default_factory=path_mandate)
    gold: dict[str, Any] = dataclasses.field(default_factory=dict)  # caractéristiques changées du métal
    refs: frozenset[str] = frozenset({A})  # B et C non remplis, comme recommandé tant qu'A travaille seul
    account_ref: str = A

    def __post_init__(self) -> None:
        if self.account_ref != A and self.refs == frozenset({A}):
            self.refs = frozenset({self.account_ref})


class Path:
    """Un compte, un mandat, un terminal factice. ``hook`` s'exécute à l'entrée de chaque lecture et de l'écriture."""

    def __init__(self, settings: PathSettings | None = None) -> None:
        self.settings = settings or PathSettings()
        self.account_ref = self.settings.account_ref
        ref = self.account_ref
        self.config = CONFIG if ref == A else demo_config(account_ref=ref, secret_ref=f"{ref}.password")
        self.clock = FixedClock(START)
        self.broker = FakeBroker(
            clock=self.clock,
            account=account(),
            symbols=(_gold(self.settings.gold), fx_symbol()),
        )
        self.broker.connect(LOGIN, SERVER, PASSWORD)
        # Le gardien du compte et le contrôle d'entrée du connecteur (jalon 1.7.2, ADR 0027) : voir la limite du module.
        folder = tempfile.mkdtemp(prefix="traderia-guardian-")
        weakref.finalize(self, shutil.rmtree, folder, ignore_errors=True)
        self.guardian_files = GuardianFiles(Folder(folder), LOGIN)
        self.guardian_alive = True
        self.guardian_magic: int | None = GUARDIAN_MAGIC
        self.kill_level = KillSwitchLevel.NONE
        self.outstanding = OutstandingBook(AuditTrail())
        config = guardian_config(
            self.settings.mandate,
            login=LOGIN,
            envelope_sha256=FINGERPRINT,
            managed_magics=(MAGIC,),
            now=self.clock.now(),
        )
        self.expected_guardian_config: str | None = write_config(
            self.guardian_files, config
        )  # écrite par le connecteur
        self.ask: Ask = lambda fn: fn(self.broker)
        self.hook: Callable[[str], None] = lambda step: None
        self.held_exits: list[HeldExit] = []  # sorties décidées que le juge doit voir (173-Q3) ; aucune par défaut
        self.normalizer = TimestampNormalizer(self.account_ref, TimestampConvention.UTC)
        self.journal = Journal(self.clock)
        self.entries: dict[UUID, OrderCommand] = {}
        self.comments: dict[str, UUID] = {}
        self.intents: list[TradeIntent] = []
        self.requests: list[BrokerRequest] = []  # ce qui a été préparé, dans l'ordre
        mandate_ = self.settings.mandate
        window = cycle_window(mandate_.cycle, first_start=OPENED, at=OPENED, calendar=CALENDAR)
        assert window is not None
        key = AccountKey(account_ref=self.account_ref, login=LOGIN, server=SERVER, currency="USD")
        first = opening_entry(mandate=mandate_, account=key, window=window, opened_at=OPENED, recorded_at=OPENED)
        self.store = MemoryRegister(first)
        accounts = ServiceAccounts(ExpectedAccounts(refs=self.settings.refs, templates=()))
        keeper = RegisterKeeper(port=self, clock=self.clock, calendar=CALENDAR, limits=LIMITS)
        self.refresher = RegisterRefresher(
            accounts=accounts,
            broker=self,
            control=self,
            register=keeper,
            environment=EnvironmentKind.SIMULATION,
            rewrite_after_seconds=60,
        )
        self.service = EntryJudge(
            accounts=accounts,
            broker=self,
            control=self,
            statuses=self,
            horizons=self,
            owner_keys={},
            register=keeper,
            budget=self,
            clock=self.clock,
            settings=JudgeSettings(environment=EnvironmentKind.SIMULATION, policy=POLICY),
            instruments=DeclaredInstruments(
                {ref: {GOLD: "metal:XAU/USD", "EURUSD": "fx:EUR/USD"} for ref in self.settings.refs}
            ),
        )
        self.quote("2000.00")

    # --- marché et temps --------------------------------------------------------------------------------------------

    def quote(self, bid: str, *, after: float = 1) -> None:
        self.clock.advance(after)
        self.broker.push_tick(GOLD, D(bid), D(bid) + D("0.20"))

    @property
    def state(self) -> MandateLedgerState:
        last = self.store.reading().last_state
        assert last is not None
        return last

    # --- juger, signer, envoyer -------------------------------------------------------------------------------------

    def intent(self, **over: Any) -> TradeIntent:
        now = self.clock.now()
        base: dict[str, Any] = {
            "account_ref": self.account_ref,
            "created_at": now,
            "expires_at": now + timedelta(seconds=60),
            "symbol": GOLD,
            "stop_loss": D("1998.50"),
            "take_profit": D("2010.00"),
        }
        return intent(**{**base, **over})

    def judge(self, wanted: TradeIntent | None = None, **over: Any) -> Judgement:
        chosen = wanted or self.intent(**over)
        self.intents.append(chosen)
        return self.service.judge(chosen)

    def sign(self, wanted: TradeIntent, judged: Judged) -> OrderCommand:
        """Refuse tout ce que l'un des deux moteurs a refusé : la même porte qu'en production."""
        command = assemble_order_command(
            intent=wanted,
            risk=judged.risk,
            compliance=judged.compliance,
            binding=AccountBinding(
                account_ref=self.account_ref,
                mode=TradingMode.DEMO,
                expected_login=LOGIN,
                expected_server=SERVER,
                magic=MAGIC,
            ),
            keyring=RING,
            now=self.clock.now(),
            settings=CommandSettings(),
        )
        self.entries[command.command_id] = command
        self.comments[command.comment] = command.command_id
        self.journal.add(command)
        return command

    def dispatcher(self, broker: BrokerPort | None = None) -> Dispatcher:
        port = broker or self.broker
        verifier = CommandVerifier(
            keyring=RING,
            expected=self.config,
            account_info=port.account_info,
            terminal_info=port.terminal_info,
        )

        def prepare(command: Command) -> Callable[[], BrokerTradeResult]:
            request = prepare_request(command, self.readings(command, port), PREPARATION)
            self.requests.append(request)
            if isinstance(port, Mt5Broker):
                return port.prepare_send(request)
            return lambda: port.send(request)

        return Dispatcher(
            journal=self.journal,
            verify=verifier,
            prepare=prepare,
            entry_doubts=self.entry_doubts,
            stop_move_unknown=lambda ticket: False,
            stop_state=lambda ref: KillSwitchState(level=self.kill_level, since=OPENED),
            clock=self.clock,
            modifications=no_previous_modification(),
        )

    @functools.cached_property
    def guardian(self) -> FileGuardian:
        """Créé à la première lecture, sur le courtier du banc à ce moment : un banc dérivé peut l'avoir remplacé."""
        return FileGuardian(self.guardian_files, self.broker, self.clock, guardian_magic=GUARDIAN_MAGIC)

    def entry_gate(self) -> EntryGate:
        return EntryGate(
            account_ref=self.account_ref,
            files=self.guardian_files,
            expected_config_sha256=lambda: self.expected_guardian_config,
            expected_rules=lambda: GuardianRules(qualified_ea_version=EA_VERSION),
            guardian_magic=self.guardian_magic,
            managed_magics=frozenset({MAGIC}),
            outstanding=self.outstanding,
            clock=self.clock,
        )

    def entry_doubts(self, account_ref: str) -> tuple[str, ...]:
        """Le contrôle d'entrée du connecteur. Gardien « vivant » : il publie son état juste avant la lecture, à la
        place de « il a écrit dans la dernière seconde » ; jamais une preuve du vrai gardien."""
        if self.guardian_alive:
            self.guardian.publish_status()
        return self.entry_gate()(account_ref)

    def readings(self, command: Command, port: BrokerPort) -> Readings:
        """Ce que la passerelle lit juste avant d'envoyer, par le même port que l'envoi."""
        at = self.clock.now()
        source: dict[str, Any] = {"source": port, "mode": TradingMode.DEMO, "account_ref": self.account_ref}
        name = command.symbol
        return Readings(
            read_at=at,
            account_ref=self.account_ref,
            login=LOGIN,
            server=SERVER,
            data_origin=port.data_origin,
            positions=port.positions(),
            orders=port.open_orders(),
            spec=translate.symbol_spec(port.symbol_info(name), server=SERVER, captured_at=at, **source),
            tick=translate.tick(port.last_tick(name), symbol=name, normalizer=self.normalizer, **source),
            now=self.clock.now(),
        )

    def enter(self, **over: Any) -> OrderCommand:
        """Une entrée de bout en bout ; échoue si l'un des deux moteurs la refuse."""
        wanted = self.intent(**over)
        judged = self.judge(wanted)
        assert isinstance(judged, Judged), judged
        command = self.sign(wanted, judged)
        self.dispatcher().dispatch(command)
        return command

    # --- sorties ----------------------------------------------------------------------------------------------------

    def duty(self, ticket: int) -> ExitDuty:
        return ExitDuty(
            account_ref=self.account_ref, position_ticket=ticket, reason=ManagementReason.RISK_ENGINE, commands=()
        )

    def exit_step(self, duty: ExitDuty, send: Callable[[Command], object] | None = None) -> tuple[ExitDuty, ExitAdvice]:
        """Un tour du suivi d'une sortie : lire les positions, suivre l'avis, signer et envoyer s'il le faut."""
        held = {p.ticket: p for p in self.ask(lambda b: b.positions())}
        reading = PositionsReading(at=self.clock.now(), tickets=frozenset(held))
        advice = next_step(duty, positions=reading, read=self.journal.moves.get, now=self.clock.now())
        if advice.step is ExitStep.ISSUE:
            command = self.closing(held[duty.position_ticket])
            (send or self.dispatcher().dispatch)(command)
            issued = IssuedExit(command_id=command.command_id, expires_at=command.expires_at)
            duty = replace(duty, commands=(*duty.commands, issued))
        return duty, advice

    def closing(self, held: Any, volume: str | None = None) -> ManagementCommand:
        return self._managing(
            held,
            action=ManagementAction.CLOSE if volume is None else ManagementAction.PARTIAL_CLOSE,
            close_volume_lots=None if volume is None else D(volume),
        )

    def tightening(self, held: Any, stop: str) -> ManagementCommand:
        return self._managing(held, action=ManagementAction.MOVE_STOP, new_stop_loss=D(stop))

    def cancelling(self, order: Any) -> ManagementCommand:
        return self._managing(
            None, action=ManagementAction.CANCEL_PENDING, symbol=order.symbol, order_ticket=order.ticket
        )

    def _managing(self, held: Any, **over: Any) -> ManagementCommand:
        now = self.clock.now()
        base: dict[str, Any] = {
            "reason": ManagementReason.RISK_ENGINE,
            "account_ref": self.account_ref,
            "management_intent_id": None,
            "risk_decision_id": None,
            "compliance_decision_id": None,
            "created_at": now,
            "expires_at": now + timedelta(seconds=30),
            "expected_login": LOGIN,
            "expected_server": SERVER,
            "position_ticket": held and held.ticket,
            "position_side": held and held.side,
            "position_volume_lots": held and held.volume,
            "current_stop_loss": held and held.stop_loss,
            "close_volume_lots": None,
            "new_stop_loss": None,
        }
        if held:
            base["symbol"] = held.symbol
        command = RING.sign(management(**{**base, **over}))
        self.journal.add(command)
        return command

    # --- ports : courtier -------------------------------------------------------------------------------------------

    def broker_facts(self, account_ref: str, symbol: str | None, others: frozenset[str]) -> BrokerFacts:
        assert not others
        self.hook("broker_facts")
        started = self.clock.now()
        orders = self.ask(lambda b: b.open_orders())
        info, terminal = self.ask(lambda b: b.account_info()), self.ask(lambda b: b.terminal_info())
        positions = self.ask(lambda b: b.positions())
        captured = self.clock.now()
        deals = self.ask(lambda b: b.history_deals(0, 2**33))
        source: dict[str, Any] = {"source": self.broker, "mode": TradingMode.DEMO, "account_ref": account_ref}
        names = {symbol or GOLD, *(p.symbol for p in positions), *(o.symbol for o in orders)}
        ticks = {name: self.ask(lambda b, n=name: b.last_tick(n)) for name in names}  # type: ignore[misc]
        facts: dict[str, SymbolFacts] = {}
        for name, raw in ticks.items():
            spec = self.ask(lambda b, n=name: b.symbol_info(n))  # type: ignore[misc]
            facts[name] = SymbolFacts(
                spec=translate.symbol_spec(spec, server=SERVER, captured_at=captured, **source),
                tick=translate.tick(raw, symbol=name, normalizer=self.normalizer, **source),
                margins={side: self._margin(name, side, raw.ask, captured) for side in Side},
            )
        return BrokerFacts(
            resting=RestingOrders(orders=tuple(_resting(o) for o in orders), started_at=started),
            account=translate.account_snapshot(
                info,
                terminal,
                positions,
                snapshot_id=uuid7(),
                captured_at=captured,
                server_time_raw_msc=ticks[symbol or GOLD].time_msc,
                normalizer=self.normalizer,
                **source,
            ),
            deals=tuple(self._deal(d, captured, source) for d in deals),
            symbols=facts,
            server_clock=ServerClockSample(
                account_ref=account_ref,
                measured_at_utc=captured,
                server_time_raw=int(captured.timestamp()),
                offset_seconds=0,
            ),
            other_accounts=(),
        )

    def _deal(self, deal: Any, at: datetime, source: dict[str, Any]) -> DealRecord:
        return translate.deal_record(
            deal,
            login=LOGIN,
            server=SERVER,
            currency="USD",
            record_id=uuid7(),
            recorded_at=at,
            normalizer=self.normalizer,
            resolve_command=self.comments.get,
            **source,
        )

    def _margin(self, symbol: str, side: Side, price: Decimal, at: datetime) -> MarginReading:
        kind = BrokerOrderType.BUY if side is Side.BUY else BrokerOrderType.SELL
        per_lot = self.ask(lambda b: b.calc_margin(kind, symbol, D(1), price))
        return MarginReading(account_ref=self.account_ref, symbol=symbol, side=side, per_lot=per_lot, measured_at=at)

    # --- ports : contrôle -------------------------------------------------------------------------------------------

    def control_facts(self, i: TradeIntent, symbols: frozenset[str]) -> ControlFacts:
        self.hook("control_facts")
        now = self.clock.now()
        return ControlFacts(
            mandate=MandateReading(mandate=self.settings.mandate, sha256=FINGERPRINT),
            command_owners=dict.fromkeys(self.entries, self.settings.mandate.mandate_id),
            kill_switch=KillSwitchReading(
                account_ref=self.account_ref,
                state=KillSwitchState(level=KillSwitchLevel.NONE, since=OPENED),
                read_at=now,
            ),
            integrity=IntegrityReading(allows_new_risk=True, checked_at=now),
            calendar=CalendarReading(
                captured_at=now, events=(event(time_utc=now + timedelta(hours=6), captured_at=now),)
            ),
            measures={
                s: measures(s, account_ref=self.account_ref, measured_at=now, cost_per_lot=2 * COMMISSION)
                for s in symbols
            },
            history=IntentHistory(
                since=OPENED,
                intents=tuple(self.intents),
                commanded=frozenset(c.intent_id for c in self.entries.values()),
            ),
        )

    def register_facts(self, account_ref: str, symbols: frozenset[str]) -> RegisterFacts:
        self.hook("register_facts")
        mandate_id = self.settings.mandate.mandate_id
        return RegisterFacts(
            mandate=self.settings.mandate,
            command_owners=dict.fromkeys(self.entries, mandate_id),
            measures={
                s: measures(s, account_ref=self.account_ref, measured_at=self.clock.now(), cost_per_lot=2 * COMMISSION)
                for s in symbols
            },
            mandate_expired=self.clock.now() >= self.settings.mandate.valid_until,  # dernier signé, même expiré
        )

    def unsettled_entries(self, account_ref: str, *, as_of: datetime) -> UnsettledEntries:
        self.hook("unsettled_entries")
        known = [
            SignedEntry(command_id=c, settled_at=m.at if m.status in TERMINAL_STATES else None)
            for c, m in self.journal.moves.items()
            if c in self.entries
        ]
        return unsettled_entries(known, as_of=as_of, read_at=self.clock.now())

    def exits_due(self, account_ref: str, *, as_of: datetime) -> ExitsDue:
        self.hook("exits_due")
        return exits_due(self.held_exits, account_ref, as_of=as_of, read_at=self.clock.now())

    def verified_status(
        self, strategy_id: str, version: str, public_keys: Mapping[str, Ed25519PublicKey]
    ) -> VerifiedStatus:
        self.hook("verified_status")
        return status()

    def registered_horizon(self, strategy_id: str, version: str) -> StrategyHorizon:
        self.hook("registered_horizon")
        return StrategyHorizon.INTRADAY

    def availability(self, *args: Any, **kwargs: Any) -> Any:
        self.hook("availability")
        return FakeBudget(PLENTY).availability(*args, **kwargs)

    def register(self, account_ref: str, mandate_id: str) -> RegisterReading:
        self.hook("register")
        return self.store.reading()

    def record(self, entries: Any, state: MandateLedgerState, *, after: datetime | None) -> None:
        self.hook("record")
        self.store.record(entries, state, after=after)


STEPS = (
    "broker_facts",
    "unsettled_entries",
    "exits_due",
    "control_facts",
    "verified_status",
    "registered_horizon",
    "register",
    "record",
    "availability",
)
"""Toutes les lectures et l'écriture d'un jugement ; un test vérifie que la liste est complète."""

REFRESH_STEPS = ("broker_facts", "register_facts", "register", "record")
"""Les mêmes, pour une mise à jour du registre sans intention."""


def _gold(change: dict[str, Any]) -> FakeSymbol:
    base = gold_symbol()
    return replace(base, info=replace(base.info, **change), commission_per_lot=COMMISSION)


def _resting(order: Any) -> RestingOrder:
    assert order.state is OrderState.PLACED
    return RestingOrder(
        ticket=order.ticket,
        symbol=order.symbol,
        side=order.order_type.side,
        volume_lots=order.volume_current,
        price=order.price_open,
        stop_loss=order.stop_loss,
        comment=order.comment,
    )
