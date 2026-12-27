"""Service de contrôle **simulé** d'un compte de session : composition, début, passages et fin (ADR 0044).

Rien n'est décidé ici : chaque partie garde ses règles, ce module les relie. Une session tient en quatre temps.

1. ``start_session`` prend le verrou, juge le démarrage et prend le bail.
2. La composition se construit alors, avant l'événement « session commencée » : courtier factice au capital du mandat,
   portée de simulation, clé éphémère, premières cotations, ouverture du registre. Une panne ou un refus rend tout. Un
   marché fermé refuse donc le démarrage : sans prix, le registre n'a pas de lecture du compte.
3. ``run`` enchaîne les passages. Le fichier de demande d'arrêt est relu à chacun ; le contrôle d'entrée le relit aussi
   juste avant chaque envoi.
4. ``close`` rend le bail, puis le verrou.

Le contrôle du gardien n'est pas demandé, et le service le dit à chaque démarrage. Rien ici ne parle à MetaTrader 5.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import Final
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from traderia.config.accounts import ExpectedAccounts, SimulatedAccountConfig
from traderia.config.simulation_control import SimulationControl
from traderia.config.simulation_loop import SimulationLoop
from traderia.config.simulation_market import SimulationMarket
from traderia.config.simulation_service import SimulationService
from traderia.control.boundaries import mandate_for_account
from traderia.control.commands import AccountBinding, CommandSettings
from traderia.control.compliance.instruments import DeclaredInstruments
from traderia.control.entry_proofs import EntryProofs
from traderia.control.exit_issuance import ExitIssuer
from traderia.control.issuance import CommandIssuer
from traderia.control.keys import HmacKeyRing
from traderia.control.kill_switch import KillSwitch
from traderia.control.risk.assemble import RiskAssemblyLimits
from traderia.control.risk.rules import RiskSettings
from traderia.control.simulation import SimulationStatus, ephemeral_keyring
from traderia.control.stop_request import StopRequest
from traderia.control_service.earlier_intents import EarlierIntents
from traderia.control_service.exit_alerts import ExitAlerts
from traderia.control_service.exit_recovery import ExitRecovery, RecoveryPhase
from traderia.control_service.judge import EntryJudge, JudgeSettings
from traderia.control_service.loop import LoopSettings, SimulatedAccountLoop
from traderia.control_service.mandate_exits import MandateExits
from traderia.control_service.refresh import RegisterRefresher
from traderia.control_service.register import RegisterKeeper
from traderia.control_service.register_opening import RegisterOpening, RegisterOpeningRefusedError
from traderia.control_service.session_closing import SessionExits
from traderia.control_service.simulated_entries import DeclaredStrategy, MarketEntriesOnly
from traderia.control_service.simulated_limits import marks
from traderia.control_service.simulated_pace import SimulatedPace
from traderia.control_service.simulated_run import Phase, SessionState, SimulatedSession
from traderia.control_service.simulated_session import EmergencyStop, read_sessions
from traderia.control_service.simulated_start import (
    SessionBusyError,
    StartRefusedError,
    check_stop,
    constate_sessions,
    start_session,
)
from traderia.control_service.simulated_stops import emergency_stops
from traderia.control_service.startup import ServiceAccounts, cycle_calendar
from traderia.core.contracts import ManagementCommand, Mandate, SymbolSpec, TradingMode
from traderia.core.contracts.compliance import RateLimitPolicy
from traderia.core.contracts.enums import DataOrigin, ManagementAction
from traderia.core.ids import order_comment
from traderia.core.ports import BrokerOrder, BrokerTradeResult, Clock
from traderia.core.provenance import EnvironmentKind
from traderia.mt5 import translate
from traderia.mt5.command_checks import CommandVerifier
from traderia.mt5.dispatch import Command, Dispatcher
from traderia.mt5.errors import UnknownOrdersError
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.gateway import AccountGateway
from traderia.mt5.modifications import Modifications, modification_interval
from traderia.mt5.outcome_reports import OutcomeReports, traced_for
from traderia.mt5.prepare import PreparationLimits, Readings, prepare_request
from traderia.mt5.reconcile import OutstandingBook
from traderia.mt5.simulation_gate import GUARDIAN_NOT_ASKED, SimulationEntryGate
from traderia.mt5.simulation_settling import UnknownOutcomes
from traderia.mt5.simulation_stop import simulation_kill_switch, simulation_stops
from traderia.mt5.timestamps import TimestampConvention, TimestampNormalizer
from traderia.mt5.undated_prices import PriceReader, ReadPrice
from traderia.observability.logging import get_logger
from traderia.storage.db.command_journal import CommandJournalError, nothing_was_written
from traderia.storage.db.service_states import BeatStatus

from .broker import BrokerFactsReader
from .command_journal import CommandOutcomeReader, JournalEntriesReader
from .control_facts import ControlFactsReader, RegisterFactsReader
from .entry_sending import SignedEntrySender
from .exit_sending import BookNoter, SignedExitSender
from .exits import ExitPositionsFeed
from .position_origins import BrokerOrigins
from .register import Register
from .signed_mandate import SimulatedLastMandate
from .simulated_broker import QuotePump, QuoteSource, fake_symbols, open_fake_broker, utc_server_clock
from .simulated_facts import ClosedBars, SimulatedCalendar, SimulatedIntegrity, SimulatedMeasures, check_same_market
from .simulated_ports import SimulatedRun, SimulatedStart
from .simulated_steps import SETTLING_ERRORS, GuardedSend, SimulatedSteps, StepParts
from .simulated_stores import CommandBase, LeasedAccount, SimulatedStores

_log = get_logger(__name__)

_SIMULATION: Final = EnvironmentKind.SIMULATION
_RISK: Final = RiskSettings()  # un seul objet : les entrées et les fermetures du mandat suivent les mêmes réglages
_CLOSES: Final = frozenset({ManagementAction.CLOSE, ManagementAction.PARTIAL_CLOSE})
WORKER: Final = "simulated-control"


@dataclass(frozen=True, slots=True, kw_only=True)
class SimulatedSettings:
    """Réglages lus dans les fichiers versionnés. ``directory`` : dossier d'état de la simulation, qui porte l'arrêt
    d'urgence et les demandes d'arrêt ; ``sessions`` : toutes les sessions déclarées, dont le verrou se lit au
    démarrage ; ``calendar_path`` : calendrier d'annonces déclaré ; ``cycles_path`` : bornes des cycles."""

    service: SimulationService
    loop: SimulationLoop
    control: SimulationControl
    market: SimulationMarket
    policy: RateLimitPolicy
    cycles_path: Path
    calendar_path: Path
    directory: Path
    sessions: tuple[str, ...]
    public_keys: Mapping[str, Ed25519PublicKey]

    def account(self, account_ref: str) -> SimulatedAccountConfig:
        broker = self.service.broker
        return SimulatedAccountConfig(
            account_ref=account_ref, expected_currency=broker.currency, expected_leverage=broker.leverage
        )

    def control_of(self, account_ref: str) -> SimulationControl:
        """Les coûts déclarés, pour le compte de cette session."""
        return self.control.model_copy(update={"account_ref": account_ref})


@dataclass(frozen=True, slots=True, kw_only=True)
class SimulatedWorld:
    """Le marché simulé, ouvert pour un démarrage seulement : arrêter ou constater n'en dépend pas."""

    clock: Clock
    monotonic: Callable[[], float]
    quotes: QuoteSource
    bars: ClosedBars


class CommandNames:
    """Commentaire d'un ordre -> commande signée qui l'a posé. Relu en base pour un commentaire encore inconnu."""

    def __init__(self, commands: CommandBase, account_ref: str) -> None:
        self._commands = commands
        self._ref = account_ref
        self._known: dict[str, UUID] = {}

    def __call__(self, comment: str) -> UUID | None:
        if comment not in self._known:
            try:
                found = self._commands.commands(self._ref)
            except CommandJournalError as error:
                raise ValueError(
                    "commandes du compte illisibles"
                ) from error  # aucune transaction, jamais « étrangère »
            self._known = {order_comment(state.command_id): state.command_id for state in found}
        return self._known.get(comment)


@dataclass(frozen=True, slots=True, kw_only=True)
class ComposedAccount:
    """Tout ce qui vit le temps d'une session."""

    keyring: HmacKeyRing
    broker: FakeBroker
    steps: SimulatedSteps
    session: SimulatedSession
    judge: EntryJudge
    stop: StopRequest


class _Composition:
    def __init__(
        self,
        settings: SimulatedSettings,
        stores: SimulatedStores,
        world: SimulatedWorld,
        kill_switch: KillSwitch,
        *,
        mandate: Mandate,
        leased: LeasedAccount,
    ) -> None:
        (self.ref,) = mandate.account_refs
        self.settings, self.stores, self.world, self.kill_switch = settings, stores, world, kill_switch
        self.leased, self.clock = leased, world.clock
        self.cycles = cycle_calendar(settings.cycles_path)
        self.account = settings.account(self.ref)
        control = settings.control_of(self.ref)
        points = settings.market.points
        check_same_market(control, account_ref=self.ref, symbols=frozenset(points))
        symbols = fake_symbols(settings.service.broker, points=points, control=control)
        self.names = tuple(points)
        self.broker = open_fake_broker(
            symbols, account=self.account, balance=mandate.cycle.capital_reference, clock=self.clock
        )
        self.scope = stores.open_scope(self.broker, self.account)
        self.keyring = ephemeral_keyring(self.scope)
        self.normalizer = TimestampNormalizer(self.ref, TimestampConvention.UTC)  # le courtier factice est en UTC
        self.normalizer.require_source(self.broker)  # au démarrage : ``HeldPositions`` convertit sans la source
        self.server_clock = partial(utc_server_clock, self.ref, self.clock)
        self.prices = PriceReader(
            self.broker,
            account_ref=self.ref,
            mode=TradingMode.DEMO,
            normalizer=self.normalizer,
            monotonic=world.monotonic,
            max_age_seconds=settings.service.sending.quote_max_age_seconds,
        )
        self.limits = RiskAssemblyLimits(**settings.service.reading.model_dump())
        self.facts = BrokerFactsReader(
            account_ref=self.ref,
            broker=self.broker,
            clock=self.clock,
            mode=TradingMode.DEMO,
            normalizer=self.normalizer,
            resolve_command=CommandNames(stores.commands, self.ref),
            guardian_magic=None,
            server_clock=self.server_clock,
            other_accounts=None,
            always_read=frozenset(self.names),
        )
        self.measures = SimulatedMeasures(
            environment=_SIMULATION, config=control, broker_symbols=symbols, bars=world.bars, clock=self.clock
        )
        self.integrity = SimulatedIntegrity(
            environment=_SIMULATION, verify=stores.verify, hidden_tables=stores.hidden_tables, clock=self.clock
        )
        self.calendar = SimulatedCalendar(
            environment=_SIMULATION, path=settings.calendar_path, config=control, clock=self.clock
        )
        self.register = Register(stores.register)
        self.register_facts = RegisterFactsReader(
            mandates=stores.mandates, owners=stores.register, clock=self.clock, measures=self.measures
        )
        origins = None if stores.entries is None else BrokerOrigins(self.broker, stores.entries)
        self.recovery = ExitRecovery(stores.exits, self.clock, accounts=frozenset({self.ref}), origins=origins)
        self.exit_alerts = ExitAlerts(
            self.ref,
            unconfirmed=lambda: self.recovery.unconfirmed(self.ref),
            clock=self.clock,
            monotonic=self.world.monotonic,
        )
        self.binding = AccountBinding(
            account_ref=self.ref,
            mode=TradingMode.DEMO,
            expected_login=self.account.login,
            expected_server=self.account.server,
            magic=settings.service.broker.magic,
        )
        self.pace = SimulatedPace(account_ref=self.ref, policy=settings.policy, clock=self.clock)
        self.last_mandate = SimulatedLastMandate(
            environment=_SIMULATION, account_ref=self.ref, registry=stores.mandates, clock=self.clock
        )
        self.stop = StopRequest(settings.directory, self.ref)

    # --- ce que les autres parties lisent

    def mandate_in_force(self) -> Mandate | None:
        entries = self.stores.mandates.in_force_entries(self.clock.now())
        return mandate_for_account((entry.document for entry in entries), self.ref)

    def spec(self, symbol: str) -> SymbolSpec | None:
        return translate.symbol_spec(
            self.broker.symbol_info(symbol),
            server=self.account.server,
            captured_at=self.clock.now(),
            source=self.broker,
            mode=TradingMode.DEMO,
            account_ref=self.ref,
        )

    def _reread(self) -> None:
        """Les positions seules : la liste des ordres ne retient aucune sortie (ADR 0058, § 5, point 9). Une entrée
        l'exige entière, à son contrôle puis juste avant son envoi."""
        self.broker.positions()

    # --- registre et jugement

    def open_register(self) -> None:
        RegisterOpening(
            environment=_SIMULATION,
            registers=self.register,
            broker=self.facts,
            control=self.register_facts,
            clock=self.clock,
            calendar=self.cycles,
            limits=self.limits,
        ).open(self.ref)

    def _judging(self) -> tuple[EntryJudge, RegisterRefresher]:
        accounts = ServiceAccounts(ExpectedAccounts(refs=frozenset({self.ref}), templates=()))
        keeper = RegisterKeeper(
            port=self.register, clock=self.clock, calendar=self.cycles, limits=self.limits, marks=marks
        )
        settings = JudgeSettings(environment=_SIMULATION, policy=self.settings.policy, risk=_RISK)
        declared = DeclaredStrategy(SimulationStatus(scope=self.scope, **self.settings.service.strategy.model_dump()))
        judge = EntryJudge(
            accounts=accounts,
            broker=self.facts,
            control=ControlFactsReader(
                mandates=self.stores.mandates,
                owners=self.stores.register,
                kill_switch=self.kill_switch,
                history=self.stores.history,
                settings=settings,
                clock=self.clock,
                integrity=self.integrity,
                calendar=self.calendar,
                measures=self.measures,
                unsettled=JournalEntriesReader(self.stores.commands, clock=self.clock),
                exits=self.recovery,
            ),
            statuses=declared,
            horizons=declared,
            owner_keys=self.settings.public_keys,
            register=keeper,
            budget=self.pace,
            clock=self.clock,
            settings=settings,
            instruments=DeclaredInstruments({self.ref: self.settings.market.by_symbol}),
        )
        refresher = RegisterRefresher(
            accounts=accounts,
            broker=self.facts,
            control=self.register_facts,
            register=keeper,
            environment=_SIMULATION,
            rewrite_after_seconds=self.settings.service.register_rewrite_seconds,
        )
        return judge, refresher

    # --- envoi

    def _prepare(self, command: Command) -> Callable[[], BrokerTradeResult]:
        request = prepare_request(
            command, self._readings(command), PreparationLimits(**self.settings.service.sending.model_dump())
        )
        self.pace.sent()
        return partial(self.broker.send, request)

    def _readings(self, command: Command) -> Readings:
        """Ce que la passerelle lit juste avant d'envoyer, par le même courtier que l'envoi. Une annulation ne lit ni
        prix, ni caractéristiques : rien ne doit la retenir."""
        at, info = self.clock.now(), self.broker.account_info()
        cancels = isinstance(command, ManagementCommand) and command.action is ManagementAction.CANCEL_PENDING
        price = ReadPrice() if cancels else self.prices.read(command.symbol)
        return Readings(
            read_at=at,
            account_ref=self.ref,
            login=info.login,
            server=info.server,
            data_origin=self.broker.data_origin,
            positions=self.broker.positions(),
            orders=self._pending(command),
            spec=None if cancels else self.spec(command.symbol),
            tick=price.tick,
            undated=price.undated,
            now=self.clock.now(),
        )

    def _pending(self, command: Command) -> tuple[BrokerOrder, ...] | None:
        """Une fermeture, entière ou partielle, n'en tire rien : « non lus ». Une annulation vise un ordre lu, même à
        côté d'un ordre inconnu ; absent des ordres lus, il la fait refuser. Tout le reste exige la liste entière."""
        action = command.action if isinstance(command, ManagementCommand) else None
        if action in _CLOSES:
            return None
        try:
            return self.broker.open_orders()
        except UnknownOrdersError as error:
            if action is not ManagementAction.CANCEL_PENDING:
                raise
            return error.readable

    def _gateway(self, outstanding: OutstandingBook) -> AccountGateway:
        return AccountGateway(
            self.leased.journal,
            account_ref=self.ref,
            reread=self._reread,
            book_open=lambda ref: self.recovery.phase(ref) is RecoveryPhase.OPEN,
            entry_gate=SimulationEntryGate(
                scope=self.scope,
                mandate=self.mandate_in_force,
                stop_requested=self.stop.asked,
                outstanding=outstanding,
                clock=self.clock,
            ),
            nothing_written=nothing_was_written,
            clock=self.clock,
            entries=self.leased.entries,
        )

    def _dispatcher(self, gateway: AccountGateway, outstanding: OutstandingBook) -> Dispatcher:
        note = f"signature vérifiée, clé {self.keyring.active_key_id}"
        return Dispatcher(
            journal=gateway,
            verify=CommandVerifier(
                keyring=self.keyring,
                expected=self.account,
                account_info=self.broker.account_info,
                terminal_info=self.broker.terminal_info,
            ),
            prepare=self._prepare,
            entry_doubts=gateway.entry_doubts,
            stop_move_unknown=outstanding.stop_move_unknown,
            stop_state=self.kill_switch.state,
            clock=self.clock,
            modifications=Modifications(
                interval=modification_interval(self.settings.policy),
                last_stop_move=self.leased.journal.last_stop_move,
            ),
            sending_note=lambda command: note,
            outcomes=None
            if self.leased.entries is None
            else OutcomeReports(gateway, clock=self.clock, data_origin=DataOrigin.SIMULATED),
        )

    # --- entrées

    def _entries(self, judge: EntryJudge, send: GuardedSend) -> SignedEntrySender:
        """Le pas « intention » et ses preuves. Une intention d'avant cet instant sans issue retient les ouvertures."""
        stores, started_at = self.stores, self.clock.now()
        issuer = CommandIssuer(
            stores.issuing,
            audit=stores.audit,
            keyring=self.keyring,
            binding=self.binding,
            settings=CommandSettings(),
            outcomes=stores.outcomes,
        )
        proofs = EntryProofs(
            account_ref=self.ref,
            audit=stores.audit,
            outcomes=stores.outcomes,
            keep=issuer.keep_decisions,
            clock=self.clock,
        )
        market_only = MarketEntriesOnly(judge.judge, judge.log).judge
        return SignedEntrySender(
            account_ref=self.ref,
            queue=stores.intents,
            worker=WORKER,
            judge=EarlierIntents(market_only, waiting=partial(proofs.waiting_before, started_at)).judge,
            issuer=issuer,
            send=send,
            clock=self.clock,
            proofs=proofs,
            sweep_period=timedelta(seconds=self.settings.loop.sweep_period_seconds),
        )

    # --- assemblage

    def compose(self, pump: QuotePump) -> ComposedAccount:
        stores, service, clock = self.stores, self.settings.service, self.clock
        judge, refresher = self._judging()
        outstanding = OutstandingBook(stores.audit)
        gateway = self._gateway(outstanding)
        dispatcher = self._dispatcher(gateway, outstanding)
        send = GuardedSend(dispatcher.dispatch, account_ref=self.ref)
        outcomes = CommandOutcomeReader(
            stores.commands, clock=clock, sweep_period=timedelta(seconds=self.settings.loop.sweep_period_seconds)
        )
        exits = SessionExits(
            self.recovery,
            MandateExits(
                self.recovery,
                account_ref=self.ref,
                magic=self.binding.magic,
                mandate=self.last_mandate.read,
                settings=_RISK,
                clock=clock,
            ),
            account_ref=self.ref,
            magic=self.binding.magic,
        )
        steps = SimulatedSteps(
            StepParts(
                account_ref=self.ref,
                clock=clock,
                push_quotes=pump.push,
                broker=self.broker,
                normalizer=self.normalizer,
                server_clock=self.server_clock,
                facts=self.facts,
                recovery=self.recovery,
                feed=ExitPositionsFeed(
                    recovery=self.recovery,
                    reader=self.broker,
                    account_ref=self.ref,
                    clock=clock,
                    monotonic=self.world.monotonic,
                ),
                exits=exits,
                exit_sender=SignedExitSender(
                    account_ref=self.ref,
                    recovery=self.recovery,
                    broker=self.broker,
                    spec=self.spec,
                    issuer=ExitIssuer(
                        stores.issuing,
                        audit=stores.audit,
                        book=BookNoter(self.recovery),
                        read=outcomes,
                        keyring=self.keyring,
                        binding=self.binding,
                        settings=CommandSettings(),
                    ),
                    send=send,
                    read=outcomes,
                    clock=clock,
                    alerts=self.exit_alerts,
                    price_ready=self.prices.ready,
                ),
                entry_sender=self._entries(judge, send),
                gateway=gateway,
                account=self.leased,
                unknown=UnknownOutcomes(
                    scope=self.scope,
                    unsettled=self.leased.journal.unsettled,
                    status=self.leased.journal.status,
                    command=stores.records.command,
                    settle=dispatcher.settle,
                    broker=self.broker,
                    outstanding=outstanding,
                    clock=clock,
                    clock_skew=timedelta(seconds=service.sending.clock_skew_seconds),
                    judged=traced_for,
                    expected=SETTLING_ERRORS,
                ),
                integrity=self.integrity,
                refresher=refresher,
                store=stores.execution,
                heartbeats=stores.heartbeats,
            )
        )
        session = SimulatedSession(
            self._loop(steps),
            SimulatedRun(
                account_ref=self.ref,
                stores=stores,
                broker=self.broker,
                exits=exits,
                steps=steps,
                mandate=self.last_mandate.read,
                clock=clock,
            ),
            account_ref=self.ref,
            stop_wait=timedelta(seconds=service.stop_wait_seconds),
            clock=clock,
        )
        return ComposedAccount(
            keyring=self.keyring, broker=self.broker, steps=steps, session=session, judge=judge, stop=self.stop
        )

    def _loop(self, steps: SimulatedSteps) -> SimulatedAccountLoop:
        loop = self.settings.loop
        return SimulatedAccountLoop(
            steps,
            environment=_SIMULATION,
            account_ref=self.ref,
            settings=LoopSettings(
                quote_max_age=timedelta(seconds=loop.quote_max_age_seconds),
                rebuild_retry=timedelta(seconds=loop.rebuild_retry_seconds),
                set_aside_retry=timedelta(seconds=loop.set_aside_retry_seconds),
                sweep_period=timedelta(seconds=loop.sweep_period_seconds),
                integrity_period=timedelta(seconds=self.settings.control.integrity_check_period_seconds),
                max_intents_per_pass=loop.max_intents_per_pass,
            ),
            clock=self.clock,
            monotonic=self.world.monotonic,
            alerts=self.exit_alerts,
        )


class RunningSession:
    """Une session commencée. ``close`` rend le bail et le verrou ; sans lui, le serveur les reprend plus tard. Verrou
    perdu, il n'écrit pas « arrêté » : ces lignes d'état sont peut-être déjà celles d'une autre session."""

    def __init__(self, made: ComposedAccount, port: SimulatedStart, stores: SimulatedStores, account_ref: str) -> None:
        self.account = made
        self._port = port
        self._stores = stores
        self._ref = account_ref

    def step(self) -> SessionState:
        if self.account.stop.asked():
            self.account.session.request_stop()
        return self.account.session.step()

    def run(self, sleep: Callable[[], None]) -> SessionState:
        while True:
            state = self.step()
            if state.phase in {Phase.ENDED, Phase.LOCK_LOST}:
                return state
            sleep()

    def close(self) -> None:
        try:
            if self._stores.lock.held():
                for heartbeat in self._stores.heartbeats:
                    heartbeat.beat(BeatStatus.STOPPED)
        finally:
            try:
                self._port.release_lease(self._ref)
            finally:
                self._port.release_lock()


class SimulatedService:
    def __init__(
        self,
        settings: SimulatedSettings,
        stores: SimulatedStores,
        clock: Clock,
        open_world: Callable[[Clock], SimulatedWorld],
    ) -> None:
        self._settings = settings
        self._stores = stores
        self._clock = clock
        self._open_world = open_world

    def constate(self, account_ref: str) -> tuple[str, ...]:
        """Écrit les fins manquantes, sans rien démarrer ; rend leurs comptes. ``SessionNotNamedError`` si la session
        nommée n'en a pas besoin."""
        return constate_sessions(self._port(), clock=self._clock, named=account_ref)

    def request_stop(self, account_ref: str) -> None:
        """Pose la demande que la session en cours relit à chaque passage. ``SessionNotNamedError`` pour une autre."""
        port = self._port()
        try:
            port.take_lock()
        except SessionBusyError:
            busy = True
        else:
            busy = False
            port.release_lock()
        check_stop(account_ref, busy=busy, sessions=read_sessions(self._stores.audit.events()))
        StopRequest(self._settings.directory, account_ref).ask()

    def start(self, account_ref: str) -> RunningSession:
        """``SessionBusyError`` si une session tourne, ``StartRefusedError`` avec toutes les raisons d'un refus."""
        world, kill_switch = self._open_world(self._clock), self._kill_switch((account_ref,))
        port = self._port()
        made: list[ComposedAccount] = []

        def keyring() -> HmacKeyRing:
            made.append(self._composed(account_ref, world, kill_switch, port.leased(account_ref)))
            return made[-1].keyring

        start_session(port, account_ref, clock=self._clock, keyring=keyring)
        _log.warning("simulated_service.started", account_ref=account_ref, guardian=GUARDIAN_NOT_ASKED)
        return RunningSession(made[-1], port, self._stores, account_ref)

    def _composed(
        self, account_ref: str, world: SimulatedWorld, kill_switch: KillSwitch, leased: LeasedAccount
    ) -> ComposedAccount:
        signed = self._stores.mandates.latest(account_ref)
        if signed is None:  # jugé présent sous le même verrou
            raise StartRefusedError(("aucun mandat signé pour cette session",))
        composition = _Composition(
            self._settings, self._stores, world, kill_switch, mandate=signed.document, leased=leased
        )
        pump = QuotePump(
            composition.broker,
            world.quotes,
            composition.names,
            world.clock,
            timedelta(seconds=self._settings.loop.quote_max_age_seconds),
        )
        pump.push()
        try:
            composition.open_register()
        except RegisterOpeningRefusedError as refused:
            cause = "" if refused.cause is None else f", {refused.cause.value}"
            raise StartRefusedError((f"registre non ouvert : {refused.code.value}{cause}",)) from refused
        return composition.compose(pump)

    def _kill_switch(self, sessions: tuple[str, ...]) -> KillSwitch:
        settings = self._settings
        return simulation_kill_switch(settings.directory, sessions, settings.public_keys, self._clock)

    def _stops(self, account_ref: str) -> tuple[EmergencyStop, ...] | None:
        """Tout le journal, et le verrou de **chaque** session déclarée : un verrou peut avoir perdu son arrêt."""
        sessions = tuple(dict.fromkeys((account_ref, *self._settings.sessions)))
        kill_switch = self._kill_switch(sessions)
        return emergency_stops(
            account_ref,
            recorded=simulation_stops(self._settings.directory),
            states={ref: kill_switch.state(ref) for ref in sessions},
        )

    def _port(self) -> SimulatedStart:
        return SimulatedStart(
            self._stores, account=self._settings.account, stops=self._stops, directory=self._settings.directory
        )


__all__ = [
    "ComposedAccount",
    "RunningSession",
    "SimulatedService",
    "SimulatedSettings",
    "SimulatedWorld",
]
