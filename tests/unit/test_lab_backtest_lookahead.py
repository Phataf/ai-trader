"""Aucune information future (plan 2.3 § 2.6) : vue arrêtée à l'instant, unités de temps agrégées connues à la fin de
leur période, données piégées, futur remplacé, lecture bornée du catalogue."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from tests.lab_backtest_support import (
    MONDAY,
    SIM_SYMBOL,
    bar,
    dataset_ref,
    flat_bars,
    fx_parameters,
    series_of,
    simulated_dataset,
)
from traderia.core.contracts import Bar, StrategyRef, TradeIntent
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import FixedClock
from traderia.lab.backtest import (
    REALISTIC,
    BacktestEngine,
    BacktestError,
    BarSeries,
    BookView,
    BreakoutParameters,
    BreakoutWitness,
    LookAheadError,
    MarketView,
    RandomWitness,
    SizingPolicy,
    aggregate,
    build_series,
    load_dataset_bars,
)
from traderia.lab.backtest.feed import close_time
from traderia.lab.backtest.strategy import Action, BacktestStrategy
from traderia.lab.data import DatasetCatalog, generate_bars
from traderia.lab.data.simulated import SimulationParameters, VolatilityRegime

D = Decimal
H1 = timedelta(hours=1)
M15 = timedelta(minutes=15)


# --- vue arrêtée à l'instant ------------------------------------------------------------------------------------------


def test_a_bar_is_visible_only_once_closed() -> None:
    series = series_of(flat_bars(3))
    assert MarketView(series, MONDAY + H1 - timedelta(microseconds=1)).bars("TEST", "H1") == ()
    assert len(MarketView(series, MONDAY + H1).bars("TEST", "H1")) == 1
    assert MarketView(series, MONDAY + 3 * H1).bars("TEST", "H1", 2)[-1].open_time_utc == MONDAY + 2 * H1


def test_an_aggregated_bar_is_known_only_at_the_end_of_its_period_even_with_missing_bars() -> None:
    quarter = [
        bar(MONDAY + M15 * i, "100", "101", "99", "100", timeframe="M15") for i in range(8) if i != 7
    ]  # la dernière barre de la 2e heure manque
    series = build_series(quarter, ("H1",))
    view = MarketView(series, MONDAY + H1 + 3 * M15)
    assert [b.open_time_utc for b in view.bars("TEST", "H1")] == [MONDAY]  # la 2e heure n'est pas close
    assert len(MarketView(series, MONDAY + 2 * H1).bars("TEST", "H1")) == 2
    second = MarketView(series, MONDAY + 2 * H1).bars("TEST", "H1")[-1]
    assert second.close == Decimal(100) and second.tick_volume == 30  # trois barres seulement, rien d'inventé


def test_aggregation_keeps_extremes_and_the_widest_spread() -> None:
    quarter = [
        bar(MONDAY, "100", "102", "99", "101", timeframe="M15", spread=5),
        bar(MONDAY + M15, "101", "101.5", "98", "99", timeframe="M15", spread=9),
    ]
    (hour,) = aggregate(BarSeries(quarter), "H1").bars
    assert (hour.open, hour.high, hour.low, hour.close, hour.spread_points) == (D(100), D(102), D(98), D(99), 9)
    with pytest.raises(BacktestError, match="multiple"):
        aggregate(BarSeries(flat_bars(2)), "M15")


def test_series_refuse_disorder_mixed_symbols_and_early_availability() -> None:
    bars = flat_bars(3)
    with pytest.raises(BacktestError, match="triée"):
        BarSeries([bars[1], bars[0]])
    with pytest.raises(BacktestError, match="un seul symbole"):
        BarSeries([bars[0], bar(MONDAY + H1, "1", "1", "1", "1", symbol="OTHER")])
    with pytest.raises(LookAheadError):
        BarSeries(bars, available=[b.open_time_utc for b in bars])
    with pytest.raises(BacktestError, match="unité d'exécution"):
        build_series([bars[0], bar(MONDAY, "1", "1", "1", "1", timeframe="M15", symbol="OTHER")])


@dataclass
class Spy:
    """Lit tout ce que la vue offre et vérifie que rien n'est postérieur à l'instant."""

    timeframes: tuple[Timeframe, ...] = ("H1",)
    calls: list[datetime] = field(default_factory=list)
    latest: list[datetime] = field(default_factory=list)

    @property
    def ref(self) -> StrategyRef:
        return BreakoutWitness(0, BreakoutParameters(timeframe="M15")).ref

    def on_bar(self, view: MarketView, book: BookView) -> Sequence[Action]:
        self.calls.append(view.now)
        seen = [b for symbol in view.symbols for tf in view.timeframes(symbol) for b in view.bars(symbol, tf)]
        self.latest.append(max(close_time(b) for b in seen))
        return ()


def test_the_strategy_never_sees_a_bar_closed_after_now(tmp_path: Path) -> None:
    descriptor = simulated_dataset(DatasetCatalog(tmp_path), bars=400)
    bars = load_dataset_bars(
        DatasetCatalog(tmp_path),
        dataset_ref(descriptor),
        start=descriptor.period_start,
        end=descriptor.period_end,
        clock=FixedClock(MONDAY),
    )
    spy = Spy()
    engine = BacktestEngine(
        build_series(bars, ("H1",)),
        {SIM_SYMBOL: fx_parameters(descriptor.price_source)},
        execution_timeframe="M15",
        target_rule="TOUCH",
    )
    engine.run(spy, scenario=REALISTIC, sizing=SizingPolicy())
    assert len(spy.calls) == 400
    assert all(latest <= now for latest, now in zip(spy.latest, spy.calls, strict=True))
    assert spy.calls == sorted(spy.calls)


# --- données piégées : le futur ne change aucune décision passée ------------------------------------------------------


@dataclass
class Recording:
    """Enveloppe qui consigne les intentions d'une stratégie."""

    inner: BacktestStrategy
    intents: list[TradeIntent] = field(default_factory=list)

    @property
    def ref(self) -> StrategyRef:
        return self.inner.ref

    @property
    def timeframes(self) -> tuple[Timeframe, ...]:
        return self.inner.timeframes

    def on_bar(self, view: MarketView, book: BookView) -> Sequence[Action]:
        actions = self.inner.on_bar(view, book)
        self.intents += [a for a in actions if isinstance(a, TradeIntent)]
        return actions


def simulated(seed: int, count: int = 1500) -> list[Bar]:
    params = SimulationParameters(
        symbol=SIM_SYMBOL,
        timeframe="M15",
        start=MONDAY,
        bars=count,
        initial_price=Decimal("1.10000"),
        digits=5,
        spread_points=12,
        regimes=(VolatilityRegime(label="mixed", annual_volatility=0.1, annual_drift=0.3, mean_duration_bars=50),),
    )
    return generate_bars(params, seed=seed)


def decisions(bars: list[Bar], strategy: BacktestStrategy) -> list[TradeIntent]:
    recording = Recording(strategy)
    engine = BacktestEngine(
        build_series(bars, strategy.timeframes),
        {SIM_SYMBOL: fx_parameters("sim-test")},
        execution_timeframe="M15",
        target_rule="TOUCH",
    )
    engine.run(recording, scenario=REALISTIC, sizing=SizingPolicy(initial_capital=Decimal(1000)))
    return recording.intents


def comparable(intent: TradeIntent) -> tuple[object, ...]:
    return (intent.created_at, intent.side, intent.order_type, intent.entry_price, intent.stop_loss, intent.take_profit)


@pytest.mark.parametrize(
    "factory",
    [
        lambda: BreakoutWitness(3, BreakoutParameters(timeframe="M15", trend_timeframe="H1")),
        lambda: BreakoutWitness(3, BreakoutParameters(timeframe="M15", order_type="STOP")),
        lambda: RandomWitness(3, timeframe="M15", probability=0.2),
    ],
)
def test_trapped_future_changes_no_earlier_decision(factory: Callable[[], BacktestStrategy]) -> None:
    make = factory
    original = simulated(5)
    cut = original[900].open_time_utc
    trapped = original[:900] + [
        b.model_copy(update={"open": b.open * 2, "high": b.high * 2, "low": b.low * 2, "close": b.close * 2})
        for b in original[900:]
    ]
    replaced = original[:900] + [b for b in simulated(6) if b.open_time_utc >= cut]  # un autre futur
    before = [comparable(i) for i in decisions(original, make()) if i.created_at < cut]
    for variant in (trapped, replaced):
        after = [comparable(i) for i in decisions(variant, make()) if i.created_at < cut]
        assert after == before
    assert before  # la stratégie a bien décidé avant la coupure


def test_same_seed_same_intents_different_seed_different_random_entries() -> None:
    bars = simulated(5)
    first = [comparable(i) for i in decisions(bars, RandomWitness(1, timeframe="M15", probability=0.2))]
    again = [comparable(i) for i in decisions(bars, RandomWitness(1, timeframe="M15", probability=0.2))]
    other = [comparable(i) for i in decisions(bars, RandomWitness(2, timeframe="M15", probability=0.2))]
    assert first == again and first != other


# --- lecture bornée du catalogue --------------------------------------------------------------------------------------


def test_catalog_reading_is_bounded_to_bars_entirely_inside_the_window(tmp_path: Path) -> None:
    catalog = DatasetCatalog(tmp_path)
    descriptor = simulated_dataset(catalog, bars=200)
    ref = dataset_ref(descriptor)
    start = descriptor.period_start + 10 * M15
    end = descriptor.period_start + 50 * M15 + timedelta(minutes=7)  # coupe une barre : elle est exclue
    bars = load_dataset_bars(catalog, ref, start=start, end=end, clock=FixedClock(MONDAY))
    assert bars[0].open_time_utc == start
    assert close_time(bars[-1]) <= end and len(bars) == 40
    with pytest.raises(BacktestError, match="référence"):
        load_dataset_bars(
            catalog, ref.model_copy(update={"content_sha256": "0" * 64}), start=start, end=end, clock=FixedClock(MONDAY)
        )
