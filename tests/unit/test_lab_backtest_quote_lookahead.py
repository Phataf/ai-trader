"""Aucune cotation future en backtest : la vue refuse une cotation datée après l'instant de la décision.

La source du moteur tire la cotation de la dernière barre close à l'instant, donc jamais d'un prix postérieur. Mais une
stratégie ancrée sur l'exécution accepte une cotation datée à l'instant ou après (en direct, le tick qui suit la
clôture). La vue du backtest est donc la seule frontière qui empêche une source de lui servir un prix futur. Données
fictives, provenance SIMULATED ; ces tests sont techniques et n'affirment aucun avantage de marché."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import pytest

from tests.lab_backtest_support import SIM_SYMBOL, fx_parameters
from tests.unit.test_lab_backtest_lookahead import Recording, simulated
from tests.unit.test_strategies_library import specification
from traderia.core.contracts import StrategyRef, Tick
from traderia.core.contracts.market import Timeframe
from traderia.lab.backtest import (
    REALISTIC,
    BacktestEngine,
    BookView,
    BreakoutParameters,
    BreakoutWitness,
    LookAheadError,
    MarketView,
    QuoteSource,
    ScenarioCosts,
    SizingPolicy,
    build_series,
)
from traderia.lab.backtest.feed import close_time
from traderia.lab.backtest.strategy import Action
from traderia.lab.library import BACKTEST_CONTEXT
from traderia.strategies import TREND_BREAKOUT, build_strategy

LATE = timedelta(milliseconds=1)


def shifted(source: QuoteSource, by: timedelta) -> QuoteSource:
    """La même cotation, datée ``by`` plus tard : une source qui servirait un prix postérieur à l'instant."""

    def quote(symbol: str, now: datetime) -> Tick | None:
        found = source(symbol, now)
        if found is None:
            return None
        moment = found.time_utc + by
        return found.model_copy(update={"time_utc": moment, "time_msc": int(moment.timestamp() * 1000)})

    return quote


class FutureQuotes(BacktestEngine):
    """Moteur dont la source de cotations est décalée d'une milliseconde dans le futur."""

    def quotes(self, scenario: ScenarioCosts) -> QuoteSource:
        return shifted(super().quotes(scenario), LATE)


@dataclass
class QuoteReader:
    """Lit la cotation du symbole à chaque décision et n'émet rien."""

    timeframes: tuple[Timeframe, ...] = ("M15",)
    seen: list[tuple[datetime, Tick | None]] = field(default_factory=list)

    @property
    def ref(self) -> StrategyRef:
        return BreakoutWitness(0, BreakoutParameters(timeframe="M15")).ref

    def on_bar(self, view: MarketView, book: BookView) -> Sequence[Action]:
        self.seen.append((view.now, view.quote(SIM_SYMBOL)))
        return ()


def engine(
    bars_count: int = 300, kind: type[BacktestEngine] = BacktestEngine, timeframes: tuple[Timeframe, ...] = ("H1",)
) -> BacktestEngine:
    bars = simulated(5, bars_count)
    return kind(
        build_series(bars, timeframes),
        {SIM_SYMBOL: fx_parameters("sim-test")},
        execution_timeframe="M15",
        target_rule="TOUCH",
    )


def test_a_quote_dated_one_millisecond_after_now_is_refused_by_the_view() -> None:
    moteur = engine()
    now = close_time(moteur.base[SIM_SYMBOL].bars[40])
    view = MarketView(moteur.series, now, shifted(moteur.quotes(REALISTIC), LATE))
    with pytest.raises(LookAheadError, match="cotation"):
        view.quote(SIM_SYMBOL)


def test_a_quote_dated_after_now_stops_the_backtest() -> None:
    with pytest.raises(LookAheadError, match="cotation"):
        engine(kind=FutureQuotes).run(QuoteReader(), scenario=REALISTIC, sizing=SizingPolicy())


def test_a_quote_dated_exactly_now_is_served() -> None:
    moteur = engine()
    source = moteur.quotes(REALISTIC)
    now = close_time(moteur.base[SIM_SYMBOL].bars[40])
    found = MarketView(moteur.series, now, source).quote(SIM_SYMBOL)
    assert found is not None
    assert found.time_utc == now
    assert found == source(SIM_SYMBOL, now)


def test_the_engine_own_quotes_never_trip_the_guard_over_a_full_run() -> None:
    reader = QuoteReader()
    engine(600).run(reader, scenario=REALISTIC, sizing=SizingPolicy())
    assert len(reader.seen) == 600
    assert all(tick is not None and tick.time_utc == now for now, tick in reader.seen)


def test_an_execution_anchored_strategy_runs_a_full_backtest_without_tripping_the_guard() -> None:
    spec = specification(TREND_BREAKOUT, timeframe="M15", lookback=10, trend_lookback=3)
    strategy = build_strategy(spec, BACKTEST_CONTEXT)
    recording = Recording(strategy)
    engine(600, timeframes=strategy.timeframes).run(recording, scenario=REALISTIC, sizing=SizingPolicy())
    assert recording.intents  # des intentions ancrées sur la cotation, sans cotation future
