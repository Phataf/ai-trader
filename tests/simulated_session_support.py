"""Séance de trading simulé (MVP 3) sur le banc du chantier 1 : EURUSD fictif, stratégies de la bibliothèque.

Des ticks pseudo-aléatoires, reproductibles par leur graine, passent au courtier factice ; à l'ouverture de chaque barre
M15, chaque stratégie lit les barres closes et propose ; chaque intention est jugée (Risk Engine, Compliance Engine),
signée si les deux l'acceptent, préparée et envoyée par la passerelle. Les stops et objectifs sont tenus par le serveur
factice. Le compte rendu se tire de l'historique des transactions du courtier.

Rien ici n'est une qualification ni une mesure XM : le statut admis en démo et l'horizon enregistré des stratégies sont
répondus par le banc de test, pas par le journal de la bibliothèque.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from tests.control_path_support import COMMISSION, Path, PathSettings, path_mandate
from tests.fake_broker_support import LOGIN, PASSWORD, SERVER, START, account, fx_symbol
from traderia.control.commands import CommandRefusedError
from traderia.control_service.outcomes import Judged
from traderia.core.contracts import (
    Approach,
    AssetClass,
    Bar,
    DataOrigin,
    ManagementCommand,
    OrderCommand,
    Side,
    StrategyHorizon,
    Tick,
    TradeIntent,
    TradingMode,
    ValidationStatus,
)
from traderia.core.contracts.lab import StrategySpec
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import TIMEFRAME_SECONDS, BrokerDeal, DealEntryRaw, DealReasonRaw, DealTypeRaw
from traderia.core.status_journal import VerifiedStatus
from traderia.lab.simulated_session import ClosedTrade, ExitReason, SessionRecord
from traderia.mt5 import translate
from traderia.mt5.fake_broker import FakeBroker, FakeSymbol
from traderia.strategies import MEAN_REVERSION, TREND_BREAKOUT, DeterministicStrategy, IntentContext, build_strategy

D = Decimal
R: Final = "xm-demo-r"  # terminal des essais techniques ; A observe et ne trade jamais
EURUSD: Final = "EURUSD"
TIMEFRAME: Final[Timeframe] = "M15"
STEP: Final = timedelta(seconds=TIMEFRAME_SECONDS[TIMEFRAME])
VERSIONS: Final[Mapping[str, str]] = {
    TREND_BREAKOUT.strategy_id: "1.1.0",  # 1.0.0 : stop et objectif depuis la clôture
    MEAN_REVERSION.strategy_id: "1.1.0",  # 1.0.0 : stop depuis la clôture
}
SEED: Final = 20261216
HISTORY_DAYS: Final = 5  # avant l'ouverture de la séance, pour la tendance journalière
SESSION_BARS: Final = 3 * 24 * 4  # trois jours de barres M15, dans une seule fenêtre hebdomadaire du mandat
TICK_OFFSETS: Final = (timedelta(0), timedelta(minutes=5), timedelta(minutes=10))
SPREAD: Final = D("0.00010")
POINT: Final = D("0.00001")
CHANGE: Final = UUID("0193f0a0-0000-7000-8000-00000000c003")
EXIT_REASONS: Final[Mapping[DealReasonRaw, ExitReason]] = {DealReasonRaw.SL: "STOP", DealReasonRaw.TP: "TARGET"}
CONTEXT: Final = IntentContext(R, TradingMode.DEMO, DataOrigin.SIMULATED)
PARAMETERS: Final[Mapping[str, Mapping[str, Any]]] = {
    TREND_BREAKOUT.strategy_id: {
        "timeframe": TIMEFRAME,
        "lookback": 10,
        "trend_lookback": 3,
        "stop_ranges": 2.0,
        "target_ranges": 3.0,
    },
    MEAN_REVERSION.strategy_id: {
        "timeframe": TIMEFRAME,
        "lookback": 20,
        "entry_deviations": 2.0,
        "stop_deviations": 2.0,
    },
}


def eurusd() -> FakeSymbol:
    return fx_symbol(name=EURUSD, commission_per_lot=COMMISSION)


def specs() -> tuple[StrategySpec, ...]:
    created = START - timedelta(days=30)
    return tuple(
        definition.specification(
            version=VERSIONS[definition.strategy_id],
            created_at=created,
            created_by="DEVELOPER",
            parameters=PARAMETERS[definition.strategy_id],
        )
        for definition in (MEAN_REVERSION, TREND_BREAKOUT)
    )


class SimPath(Path):
    """Le banc du chantier 1, sur le terminal R, avec un terminal factice à EURUSD seul."""

    def __init__(self, settings: PathSettings | None = None) -> None:
        super().__init__(settings)
        self.broker = FakeBroker(clock=self.clock, account=account(), symbols=(eurusd(),))
        self.broker.connect(LOGIN, SERVER, PASSWORD)

    def verified_status(
        self, strategy_id: str, version: str, public_keys: Mapping[str, Ed25519PublicKey]
    ) -> VerifiedStatus:
        """Réponse du banc, jamais du journal : aucune stratégie n'est qualifiée par cette séance."""
        self.hook("verified_status")
        return VerifiedStatus(
            strategy_id=strategy_id,
            version=version,
            status=ValidationStatus.DEMO_ADMITTED,
            change_id=CHANGE,
            anomalies=(),
        )

    def registered_horizon(self, strategy_id: str, version: str) -> StrategyHorizon:
        self.hook("registered_horizon")
        return StrategyHorizon.INTRADAY

    def _managing(self, held: Any, **over: Any) -> ManagementCommand:
        # Le banc signe ses commandes de gestion pour le compte par défaut des fabriques (A) ; ici, celui du banc.
        return super()._managing(held, **{"account_ref": self.account_ref, **over})


def sim_path() -> SimPath:
    mandate = path_mandate(
        account_refs=(R,),
        allowed_approaches=(Approach.DETERMINISTIC,),
        allowed_asset_classes=(AssetClass.FX_MAJOR,),
        allowed_symbols=(EURUSD,),
    )
    return SimPath(PathSettings(mandate=mandate, account_ref=R))


class Walk:
    """Marche reproductible en points entiers : une dérive qui change toutes les 24 barres, plus un bruit."""

    def __init__(self, seed: int) -> None:
        self.state = seed
        self.price = D("1.10000")
        self.drift = 0
        self.ticks = 0

    def _next(self) -> int:
        self.state = (1_103_515_245 * self.state + 12_345) % 2**31
        return self.state >> 16

    def step(self) -> Decimal:
        if self.ticks % (24 * len(TICK_OFFSETS)) == 0:
            self.drift = self._next() % 7 - 3
        self.ticks += 1
        self.price += D(self.drift + self._next() % 25 - 12) * POINT
        return self.price


@dataclass
class View:
    """Ce qu'une stratégie lit : les barres closes du courtier factice, traduites en UTC."""

    path: SimPath
    now: datetime

    @property
    def symbols(self) -> tuple[str, ...]:
        return (EURUSD,)

    def bars(self, symbol: str, timeframe: Timeframe, count: int | None = None) -> tuple[Bar, ...]:
        step = timedelta(seconds=TIMEFRAME_SECONDS[timeframe])
        reach = step * ((count or 10_000) + 2)
        start = int((self.now - reach).timestamp())
        broker = self.path.broker
        columns = broker.bars_range(symbol, timeframe, start, broker.server_time() + 1)
        series = translate.bars(
            columns,
            symbol=symbol,
            timeframe=timeframe,
            source=broker,
            mode=TradingMode.DEMO,
            account_ref=self.path.account_ref,
            normalizer=self.path.normalizer,
        )
        closed = tuple(b for b in series if b.open_time_utc + step <= self.now)
        return closed if count is None else closed[-count:]

    def quote(self, symbol: str) -> Tick | None:
        """Le dernier tick du courtier factice, celui auquel un ordre au marché s'exécute à cet instant."""
        broker = self.path.broker
        return translate.tick(
            broker.last_tick(symbol),
            symbol=symbol,
            source=broker,
            mode=TradingMode.DEMO,
            account_ref=self.path.account_ref,
            normalizer=self.path.normalizer,
        )


@dataclass
class Book:
    """Exposition du compte au moment de décider : position, ordre actif ou entrée signée sans issue connue."""

    path: SimPath

    def has_exposure(self, symbol: str) -> bool:
        broker = self.path.broker
        now = self.path.clock.now()
        unsettled = self.path.unsettled_entries(self.path.account_ref, as_of=now)
        return bool(broker.positions(symbol=symbol) or broker.open_orders(symbol=symbol) or unsettled.command_ids)


@dataclass
class SimulatedSession:
    seed: int = SEED
    path: SimPath = field(default_factory=sim_path)
    strategies: tuple[DeterministicStrategy, ...] = field(
        default_factory=lambda: tuple(build_strategy(s, CONTEXT) for s in specs())
    )
    intents: list[TradeIntent] = field(default_factory=list)
    judged: dict[UUID, Judged] = field(default_factory=dict)
    signed: list[OrderCommand] = field(default_factory=list)
    refused: list[TradeIntent] = field(default_factory=list)
    most_open: int = 0
    bar_count: int = 0

    def tick(self, at: datetime, bid: Decimal) -> None:
        self.path.clock.advance((at - self.path.clock.now()).total_seconds())
        self.path.broker.push_tick(EURUSD, bid, bid + SPREAD)
        self.most_open = max(self.most_open, len(self.path.broker.positions()))

    def history(self, walk: Walk, first_bar: datetime) -> None:
        """Les journées avant la séance, rejouées d'un bloc : aucune décision n'y est prise."""
        opened = first_bar - timedelta(days=HISTORY_DAYS)
        rows = []
        while opened < first_bar - STEP:
            for offset in TICK_OFFSETS:
                bid = walk.step()
                rows.append((int((opened + offset).timestamp() * 1000), bid, bid + SPREAD))
            opened += STEP
        self.path.broker.replay(EURUSD, rows)

    def decide(self) -> None:
        now = self.path.clock.now()
        for strategy in self.strategies:
            for wanted in strategy.on_bar(View(self.path, now), Book(self.path)):
                self.intents.append(wanted)
                judged = self.path.judge(wanted)
                assert isinstance(judged, Judged), judged
                self.judged[wanted.intent_id] = judged
                try:
                    command = self.path.sign(wanted, judged)
                except CommandRefusedError:
                    self.refused.append(wanted)
                    continue
                self.signed.append(command)
                self.path.dispatcher().dispatch(command)

    def run(self) -> SimulatedSession:
        walk = Walk(self.seed)
        first = START + STEP  # le banc a déjà avancé son horloge d'une seconde après START
        self.history(walk, first)
        for k in range(SESSION_BARS):
            opened = first + k * STEP
            self.tick(opened, walk.step())  # ouverture de la barre : clôture de la précédente, instant de décision
            self.decide()
            self.bar_count += 1
            for offset in TICK_OFFSETS[1:]:
                self.tick(opened + offset, walk.step())
        return self

    # --- compte rendu -------------------------------------------------------------------------------------------------

    def deals(self) -> tuple[BrokerDeal, ...]:
        broker = self.path.broker
        return broker.history_deals(0, broker.server_time() + 1)

    def refusals(self) -> tuple[tuple[str, int], ...]:
        failed: Counter[str] = Counter()
        for wanted in self.refused:
            judged = self.judged[wanted.intent_id]
            failed.update(c.rule_id for c in (*judged.risk.checks, *judged.compliance.checks) if not c.passed)
        return tuple(sorted(failed.items()))

    def trades(self) -> tuple[tuple[ClosedTrade, ...], int]:
        """Chaque entrée signée se relie à sa transaction d'entrée par l'ordre d'envoi, le côté et le volume exécuté ;
        la sortie, par le ticket de position. Jamais par le seul commentaire."""
        deals = self.deals()
        entries = [d for d in deals if d.entry_raw == DealEntryRaw.IN]
        exits = {d.position_ticket: d for d in deals if d.entry_raw == DealEntryRaw.OUT}
        assert len(entries) == len(self.signed), (len(entries), len(self.signed))
        by_intent = {i.intent_id: i for i in self.intents}
        closed: list[ClosedTrade] = []
        for command, deal in zip(self.signed, entries, strict=True):
            side = Side.BUY if deal.type_raw == DealTypeRaw.BUY else Side.SELL
            assert (side, deal.volume, deal.symbol) == (command.side, command.volume_lots, command.symbol)
            assert deal.comment == command.comment  # vérification croisée, pas la clé du lien
            out = exits.get(deal.position_ticket)
            if out is None:
                continue
            reason: ExitReason = EXIT_REASONS[
                DealReasonRaw(out.reason_raw)
            ]  # tout autre motif : KeyError, test en échec
            assert command.take_profit is not None
            closed.append(
                ClosedTrade(
                    strategy_id=by_intent[command.intent_id].source.strategy_id,
                    side=side,
                    opened_at=self.path.normalizer.to_utc(deal.time_msc // 1000),
                    closed_at=self.path.normalizer.to_utc(out.time_msc // 1000),
                    entry=deal.price,
                    stop=command.stop_loss,
                    target=command.take_profit,
                    exit=out.price,
                    exit_reason=reason,
                    volume_lots=deal.volume,
                )
            )
        closed.sort(key=lambda t: t.closed_at)
        return tuple(closed), len(entries) - len(closed)

    def record(self) -> SessionRecord:
        trades, still_open = self.trades()
        return SessionRecord(
            data_origin=self.path.broker.data_origin,
            seed=self.seed,
            symbol=EURUSD,
            timeframe=TIMEFRAME,
            bar_count=self.bar_count,
            strategies=tuple(sorted((s.ref.strategy_id, s.ref.strategy_version) for s in self.strategies)),
            intents=len(self.intents),
            signed=len(self.signed),
            sent=self.path.broker.send_count,
            refusals=self.refusals(),
            trades=trades,
            open_positions=still_open,
        )


def strategy_ids(intents: Sequence[TradeIntent]) -> set[str]:
    return {i.source.strategy_id for i in intents}
