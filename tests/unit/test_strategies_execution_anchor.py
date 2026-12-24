"""trend-breakout 1.1.0 : stop et objectif ancrés sur la cotation exécutable lue à l'instant de la décision.

Avant 1.1.0, les deux niveaux partaient de la clôture de la barre (l'offre) : un achat exécuté à la demande voyait son
stop réel allongé et son objectif réel raccourci du spread et de l'écart depuis la clôture. Données fictives,
provenance SIMULATED ; ces tests sont techniques et n'affirment aucun avantage de marché."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from tests.lab_backtest_support import MONDAY, SIM_SYMBOL, bar, fx_parameters
from tests.simulated_session_support import SimulatedSession
from tests.unit.test_lab_backtest_lookahead import simulated
from tests.unit.test_strategies_library import BREAKOUT, DOWN, FALLING, RISING, UP, Book, hours, specification
from traderia.core.contracts import Bar, DataOrigin, Side, Tick, TradeIntent, TradingMode
from traderia.core.contracts.market import Timeframe
from traderia.lab.backtest import REALISTIC, BacktestEngine, MarketView, build_series
from traderia.lab.backtest.feed import close_time
from traderia.lab.library import BACKTEST_CONTEXT
from traderia.strategies import (
    MEAN_REVERSION,
    TREND_BREAKOUT,
    CompositionError,
    IntentContext,
    StrategyDataError,
    build_strategy,
)
from traderia.strategies.components import COMPONENTS

D = Decimal
H1 = timedelta(hours=1)
QUANTUM = D("0.00001")


def quote(at: datetime, bid: str, ask: str, *, origin: DataOrigin = DataOrigin.SIMULATED) -> Tick:
    return Tick(
        account_ref="sim-lab",
        symbol="TEST",
        time_msc=int(at.timestamp() * 1000),
        time_utc=at,
        bid=D(bid),
        ask=D(ask),
        flags=0,
        data_origin=origin,
    )


@dataclass
class QuotedView:
    """Lecteur minimal avec une cotation : celui que fournirait un autre appelant."""

    now: datetime
    series: Mapping[tuple[str, Timeframe], Sequence[Bar]]
    tick: Tick | None
    symbols: tuple[str, ...] = ("TEST",)

    def bars(self, symbol: str, timeframe: Timeframe, count: int | None = None) -> tuple[Bar, ...]:
        items = tuple(self.series[symbol, timeframe])
        return items if count is None else items[-count:]

    def quote(self, symbol: str) -> Tick | None:
        return self.tick if self.tick is not None and self.tick.symbol == symbol else None


def breakout(last: tuple[str, str, str, str], daily: list[Bar], bid: str | None, ask: str | None = None) -> QuotedView:
    bars = hours(last)
    now = bars[-1].open_time_utc + H1
    tick = None if bid is None else quote(now, bid, ask or bid)
    return QuotedView(now, {("TEST", "H1"): bars, ("TEST", "D1"): daily}, tick)


def decide(view: QuotedView) -> list[TradeIntent]:
    return list(build_strategy(BREAKOUT, BACKTEST_CONTEXT).on_bar(view, Book()))


# --- T1, T2 : l'ancre est la demande pour un achat, l'offre pour une vente --------------------------------------------


def test_t1_a_buy_is_anchored_on_the_ask() -> None:
    """Clôture 100,50, amplitude 0,20 : stop 2 x 0,20 et objectif 3 x 0,20, comptés depuis la demande 100,55."""
    (intent,) = decide(breakout(UP, RISING, "100.52", "100.55"))
    assert intent.side is Side.BUY
    assert (intent.stop_loss, intent.take_profit) == (D("100.15"), D("101.15"))


def test_t2_a_sell_is_anchored_on_the_bid() -> None:
    """Clôture 99,50 : les distances se comptent depuis l'offre 99,47, à laquelle la vente s'exécute."""
    (intent,) = decide(breakout(DOWN, FALLING, "99.47", "99.50"))
    assert intent.side is Side.SELL
    assert (intent.stop_loss, intent.take_profit) == (D("99.87"), D("98.87"))


def test_t1_t2_the_distances_are_the_designed_ones_whatever_the_gap() -> None:
    for bid, ask in (("100.50", "100.50"), ("100.40", "100.43"), ("100.70", "100.74")):
        (intent,) = decide(breakout(UP, RISING, bid, ask))
        anchor = D(ask)
        assert intent.take_profit is not None
        assert (anchor - intent.stop_loss, intent.take_profit - anchor) == (D("0.40"), D("0.60"))


# --- T3 : sans cotation à jour, aucune entrée -------------------------------------------------------------------------


def test_t3_no_quote_no_entry() -> None:
    assert decide(breakout(UP, RISING, None)) == []


def test_t3_a_quote_older_than_the_decision_gives_no_entry() -> None:
    view = breakout(UP, RISING, "100.52", "100.55")
    assert view.tick is not None
    stale = view.tick.model_copy(update={"time_utc": view.now - timedelta(milliseconds=1)})
    assert decide(QuotedView(view.now, view.series, stale)) == []


def test_t3_a_quote_of_another_origin_is_refused() -> None:
    """Règle absolue 8 : une intention XM ne se construit pas sur une cotation d'une autre provenance."""
    xm = IntentContext("xm-demo-a", TradingMode.DEMO, DataOrigin.XM_DEMO)
    view = breakout(UP, RISING, "100.52", "100.55")
    series = {
        key: [b.model_copy(update={"data_origin": DataOrigin.XM_DEMO}) for b in bars]
        for key, bars in view.series.items()
    }
    with pytest.raises(StrategyDataError):
        build_strategy(BREAKOUT, xm).on_bar(QuotedView(view.now, series, view.tick), Book())


# --- T5 : version des composants --------------------------------------------------------------------------------------


def test_t5_the_anchored_components_carry_version_1_1_0() -> None:
    assert COMPONENTS["range-stop"].component_version == "1.1.0"
    assert COMPONENTS["range-target"].component_version == "1.1.0"


@pytest.mark.parametrize("component", ["range-stop", "range-target"])
def test_t5_a_spec_built_with_the_close_anchored_components_is_refused(component: str) -> None:
    old = tuple(
        c.model_copy(update={"component_version": "1.0.0"}) if c.component_id == component else c
        for c in BREAKOUT.components
    )
    with pytest.raises(CompositionError):
        build_strategy(BREAKOUT.model_copy(update={"components": old}), BACKTEST_CONTEXT)


# --- T6 : backtest, ancre sur la dernière barre close et le spread du scénario ----------------------------------------


def test_t6_the_backtest_quote_is_the_last_closed_bar_plus_the_scenario_spread() -> None:
    bars = simulated(5, 300)
    params = fx_parameters("sim-test")
    engine = BacktestEngine(
        build_series(bars, ("H1",)), {SIM_SYMBOL: params}, execution_timeframe="M15", target_rule="ONE_TICK_THROUGH"
    )
    quotes = engine.quotes(REALISTIC)
    point = params.point.value
    for index in (40, 41, 150):
        last = bars[index]
        now = close_time(last)
        found = quotes(SIM_SYMBOL, now)
        assert found is not None
        assert (found.symbol, found.time_utc, found.data_origin) == (SIM_SYMBOL, now, last.data_origin)
        assert found.bid == last.close
        assert found.ask == last.close + REALISTIC.spread_points(params, last.spread_points) * point
        # Jamais l'ouverture de la barre suivante, même un instant avant qu'elle ne soit close.
        assert quotes(SIM_SYMBOL, now + timedelta(minutes=14)) == found
    assert quotes(SIM_SYMBOL, bars[0].open_time_utc) is None


def test_t6_backtest_intents_are_anchored_on_the_quote_of_their_decision() -> None:
    bars = simulated(5, 600)
    params = fx_parameters("sim-test")
    spec = specification(TREND_BREAKOUT, timeframe="M15", lookback=10, trend_lookback=3)
    strategy = build_strategy(spec, BACKTEST_CONTEXT)
    series = build_series(bars, strategy.timeframes)
    quotes = BacktestEngine(
        series, {SIM_SYMBOL: params}, execution_timeframe="M15", target_rule="ONE_TICK_THROUGH"
    ).quotes(REALISTIC)
    found = 0
    for b in bars:
        now = close_time(b)
        for intent in strategy.on_bar(MarketView(series, now, quotes), Book()):
            tick = quotes(SIM_SYMBOL, now)
            assert tick is not None
            anchor = tick.ask if intent.side is Side.BUY else tick.bid
            assert intent.take_profit is not None
            sign = 1 if intent.side is Side.BUY else -1
            stop, target = sign * (anchor - intent.stop_loss), sign * (intent.take_profit - anchor)
            assert abs(target - D("1.5") * stop) <= D("1.25") * QUANTUM  # 3/2 amplitudes, au pas des barres près
            found += 1
    assert found


# --- T4 : séance simulée ----------------------------------------------------------------------------------------------


def test_t4_simulated_session_trend_entries_keep_the_designed_ratio() -> None:
    """À l'entrée, objectif = 1,5 x stop depuis le prix exécuté, au pas près ; le courtier factice ferme au tick
    déclencheur, donc une sortie à l'objectif vaut au moins 1,5 R et une sortie au stop au plus −1 R."""
    session = SimulatedSession().run()
    trades, _ = session.trades()
    trend = [t for t in trades if t.strategy_id == TREND_BREAKOUT.strategy_id]
    assert trend, "la séance doit fermer au moins un trade de trend-breakout"
    for t in trend:
        sign = 1 if t.side is Side.BUY else -1
        stop, target = sign * (t.entry - t.stop), sign * (t.target - t.entry)
        assert stop > 0
        assert abs(target - D("1.5") * stop) <= D("1.25") * QUANTUM, (t.entry, t.stop, t.target)
        r = sign * (t.exit - t.entry) / stop
        if t.exit_reason == "TARGET":
            assert r >= D("1.5") - D("1.25") * QUANTUM / stop
        else:
            assert r <= -1 + QUANTUM / stop


# --- T7 : mean-reversion, objectif absolu ----------------------------------------------------------------------------


def test_t7_mean_reversion_keeps_its_target_at_the_mean_whatever_the_quote() -> None:
    """Son objectif est la moyenne, un niveau absolu : il ne suit pas la cotation. Depuis mean-reversion 1.1.0, son
    stop la suit (``test_strategies_mean_reversion_anchor.py``) ; sans cotation, aucune entrée."""
    reversion = specification(MEAN_REVERSION, lookback=10)
    rows = [("100.00", "100.10", "99.90", "100.10" if i % 2 else "99.90") for i in range(10)]
    bars = [bar(MONDAY + H1 * i, *row) for i, row in enumerate([*rows, ("99.90", "99.90", "98.00", "98.00")])]
    now = bars[-1].open_time_utc + H1
    series: dict[tuple[str, Timeframe], Sequence[Bar]] = {("TEST", "H1"): bars}
    strategy = build_strategy(reversion, BACKTEST_CONTEXT)
    assert strategy.on_bar(QuotedView(now, series, None), Book()) == []
    for bid, ask in (("98.00", "98.02"), ("97.50", "97.60"), ("98.40", "98.45")):
        (intent,) = strategy.on_bar(QuotedView(now, series, quote(now, bid, ask)), Book())
        assert (intent.side, intent.take_profit) == (Side.BUY, D("100.00"))
