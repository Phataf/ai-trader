"""Intentions attendues de la parité : recalculées ici par un oracle indépendant (fractions exactes, sans aucun code de
``traderia.strategies``), puis retrouvées par la stratégie et par le moteur de backtest."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from fractions import Fraction

import pytest

from tests.lab_backtest_support import fx_parameters
from tests.strategy_parity_support import (
    H1,
    PARITY_CASES,
    PARITY_START,
    PARITY_SYMBOL,
    ExpectedIntent,
    ParityCase,
    observed,
    parity_bars,
)
from traderia.core.contracts import Bar, DataOrigin, Side, StrategyRef, TradeIntent
from traderia.core.contracts.market import Timeframe
from traderia.lab.backtest import (
    REALISTIC,
    BacktestEngine,
    BookView,
    MarketView,
    SizingPolicy,
    TargetRule,
    build_series,
)
from traderia.lab.backtest.strategy import Action, BacktestStrategy
from traderia.lab.library import BACKTEST_CONTEXT, library_factory
from traderia.strategies import build_strategy

BARS = parity_bars()
BREAKOUT, REVERSION = PARITY_CASES


def cents(value: Fraction) -> Decimal:
    """Arrondi au centième, au pair (``round`` d'une fraction)."""
    return Decimal(round(value * 100)).scaleb(-2)


def intent(hour: int, side: Side, stop: Fraction, target: Fraction) -> ExpectedIntent:
    return ExpectedIntent(PARITY_START + H1 * hour, PARITY_SYMBOL, side, cents(stop), cents(target))


ASK_SPREAD = Fraction(10, 100_000)
"""Spread du scénario REALISTIC sur l'instrument de test (plancher de 10 points de 0,00001, barres sans spread)."""


def breakout_oracle() -> Iterator[ExpectedIntent]:
    """Canal de 10 barres, 3 jours de tendance, stop à 2 amplitudes, objectif à 3, comptés depuis la cotation
    exécutable à la décision (trend-breakout 1.1.0) : la demande (clôture + spread) pour un achat, l'offre (clôture)
    pour une vente."""
    for hour in range(11, len(BARS) + 1):
        past, close = BARS[hour - 11 : hour - 1], Fraction(BARS[hour - 1].close)
        day = hour // 24  # nombre de journées entièrement closes
        if day < 4:
            continue
        trend = BARS[24 * day - 1].close - BARS[24 * (day - 3) - 1].close
        width = sum((Fraction(b.high) - Fraction(b.low) for b in past), Fraction(0)) / 10
        if close > max(b.high for b in past) and trend > 0:
            ask = close + ASK_SPREAD
            yield intent(hour, Side.BUY, ask - 2 * width, ask + 3 * width)
        if close < min(b.low for b in past) and trend < 0:
            yield intent(hour, Side.SELL, close + 2 * width, close - 3 * width)


def reversion_oracle() -> Iterator[ExpectedIntent]:
    """Écart d'au moins 2 écarts types à la moyenne de 10 barres, stop à 2 écarts types, objectif à la moyenne."""
    for hour in range(11, len(BARS) + 1):
        past, close = [Fraction(b.close) for b in BARS[hour - 11 : hour - 1]], Fraction(BARS[hour - 1].close)
        mean = sum(past, Fraction(0)) / 10
        variance = sum(((p - mean) * (p - mean) for p in past), Fraction(0)) / 10
        if variance == 0 or (close - mean) * (close - mean) < 4 * variance:
            continue
        side = Side.BUY if close < mean else Side.SELL
        distance = 2 * Fraction((Decimal(variance.numerator) / Decimal(variance.denominator)).sqrt())
        yield intent(hour, side, close - distance if side is Side.BUY else close + distance, mean)


@dataclass
class Book:
    exposed: bool = False

    def has_exposure(self, symbol: str) -> bool:
        return self.exposed


def replay(case: ParityCase, book: Book) -> list[TradeIntent]:
    strategy = build_strategy(case.spec, BACKTEST_CONTEXT)
    series = build_series(BARS, strategy.timeframes)
    instrument = fx_parameters("sim-test").model_copy(update={"symbol": PARITY_SYMBOL})
    quotes = BacktestEngine(
        series, {PARITY_SYMBOL: instrument}, execution_timeframe="H1", target_rule="ONE_TICK_THROUGH"
    ).quotes(REALISTIC)
    return [i for b in BARS for i in strategy.on_bar(MarketView(series, b.open_time_utc + H1, quotes), book)]


def test_the_expected_breakouts_match_an_independent_calculation() -> None:
    assert tuple(breakout_oracle()) == BREAKOUT.expected


def test_the_expected_reversions_match_an_independent_calculation() -> None:
    assert tuple(reversion_oracle()) == REVERSION.expected


@pytest.mark.parametrize("case", PARITY_CASES, ids=lambda c: c.name)
def test_the_strategy_gives_the_expected_intents(case: ParityCase) -> None:
    intents = replay(case, Book())
    assert observed(intents) == case.expected
    assert {i.side for i in intents} == {Side.BUY, Side.SELL}
    assert {i.data_origin for i in intents} == {DataOrigin.SIMULATED}
    assert replay(case, Book(exposed=True)) == []


@dataclass
class Recording:
    """Consigne les intentions rendues dans le moteur et les instants où le symbole était libre."""

    inner: BacktestStrategy
    intents: list[TradeIntent] = field(default_factory=list)
    free: list[datetime] = field(default_factory=list)

    @property
    def ref(self) -> StrategyRef:
        return self.inner.ref

    @property
    def timeframes(self) -> tuple[Timeframe, ...]:
        return self.inner.timeframes

    def on_bar(self, view: MarketView, book: BookView) -> Sequence[Action]:
        if not book.has_exposure(PARITY_SYMBOL):
            self.free.append(view.now)
        actions = self.inner.on_bar(view, book)
        self.intents += [a for a in actions if isinstance(a, TradeIntent)]
        return actions


@pytest.mark.parametrize("rule", ["TOUCH", "ONE_TICK_THROUGH"])
@pytest.mark.parametrize("case", PARITY_CASES, ids=lambda c: c.name)
def test_the_backtest_engine_side_of_the_parity(case: ParityCase, rule: TargetRule) -> None:
    """Dans le moteur, une exposition ouverte masque des intentions : celles qui restent sont celles attendues, quelle
    que soit la règle des objectifs."""
    recording = Recording(library_factory(case.spec)(0))
    instrument = fx_parameters("sim-test").model_copy(update={"symbol": PARITY_SYMBOL})
    engine = BacktestEngine(
        build_series(BARS, recording.timeframes),
        {PARITY_SYMBOL: instrument},
        execution_timeframe="H1",
        target_rule=rule,
    )
    engine.run(recording, scenario=REALISTIC, sizing=SizingPolicy(initial_capital=Decimal(1_000_000)))
    assert observed(recording.intents) == case.expected_when_free(recording.free)
    assert 0 < len(recording.intents) < len(case.expected)


def test_the_bars_are_continuous_and_simulated() -> None:
    moments = [b.open_time_utc for b in BARS]
    assert moments == [PARITY_START + timedelta(hours=i) for i in range(240)]
    assert all(isinstance(b, Bar) and b.data_origin is DataOrigin.SIMULATED for b in BARS)
