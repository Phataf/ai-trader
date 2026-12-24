"""Moteur de backtest (jalon 2.3) : exécution simulée prudente, coûts, tailles, marge, gestion, données manquantes.

Instrument fictif : 1 unité de prix vaut 1 unité de monnaie par lot ; capital 100, risque 1 % (1 unité de monnaie).
Barres en cours acheteur, cours vendeur = bid + spread (H-BT-01)."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from decimal import Decimal
from typing import Any, cast

import pytest

from tests.lab_backtest_support import (
    MONDAY,
    REF,
    Scripted,
    at,
    bar,
    entry,
    flat_bars,
    manage,
    parameters,
    series_of,
)
from traderia.core.contracts import Bar, ManagementAction, OrderType, Side
from traderia.lab.backtest import (
    GROSS,
    REALISTIC,
    BacktestEngine,
    BacktestError,
    BookView,
    InstrumentParameters,
    LookAheadError,
    MarketView,
    RunOutcome,
    ScenarioCosts,
    SizingPolicy,
    TargetRule,
    summarize,
    trade_count,
)
from traderia.lab.backtest.strategy import Action

D = Decimal
H1 = timedelta(hours=1)


def rows(*items: tuple[str, str, str, str, int], start_index: int = 0) -> list[Bar]:
    return [
        bar(MONDAY + H1 * (start_index + i), o, h, low, c, spread=spread)
        for i, (o, h, low, c, spread) in enumerate(items)
    ]


FLAT = ("100.00", "100.10", "99.90", "100.00", 0)


def run(
    bars: list[Bar],
    script: dict[Any, Any],
    *,
    scenario: ScenarioCosts = REALISTIC,
    instrument: InstrumentParameters | None = None,
    sizing: SizingPolicy | None = None,
    target_rule: TargetRule = "TOUCH",  # moteur 1.0.0 : ses tests restent ceux d'avant
    **options: Any,
) -> RunOutcome:
    engine = BacktestEngine(
        series_of(bars),
        {"TEST": instrument or parameters()},
        execution_timeframe=bars[0].timeframe,
        target_rule=target_rule,
    )
    return engine.run(Scripted(script), scenario=scenario, sizing=sizing or SizingPolicy(), **options)


def once(*actions: Action) -> Any:
    def act(view: MarketView, book: BookView) -> Sequence[Action]:
        return actions

    return act


def kinds(outcome: RunOutcome) -> list[str]:
    return [event.kind for event in outcome.events]


# --- ordre au marché, coûts, R ------------------------------------------------------------------------------------


def costly() -> InstrumentParameters:
    return parameters(slippage_points="5", commission_per_lot_per_side="1")


def market_case() -> list[Bar]:
    return rows(
        FLAT,
        FLAT,
        ("100.00", "100.10", "99.90", "100.00", 20),  # exécution : ask = 100,20, glissement 0,05
        ("100.50", "102.50", "100.40", "102.00", 0),  # objectif touché
        ("102.00", "102.10", "101.90", "102.00", 0),
    )


def test_market_buy_pays_spread_slippage_and_commission_on_both_sides() -> None:
    intent = entry(at(2), Side.BUY, "99.00", target="102.00")
    outcome = run(market_case(), {at(2): once(intent)}, instrument=costly())
    (trade,) = outcome.trades
    assert trade.entry_price == D("100.25")  # ouverture + spread + glissement
    assert trade.volume == D("0.80")  # 1 / (100,25 - 99,00), arrondi vers le bas au pas
    assert (trade.exit_reason, trade.exit_price) == ("TARGET", D("102.00"))  # sans glissement ni amélioration
    assert trade.risk_money == D("1.0000")
    assert trade.price_pnl == D("1.4000")
    assert trade.commission == D("-1.60")
    assert trade.spread_cost == D("0.160") and trade.slippage_cost == D("0.040")
    assert trade.net_pnl == D("-0.2000")
    assert outcome.final_balance == D("99.8000")
    summary = summarize(outcome)
    assert summary["mean_r"] == pytest.approx(-0.2)
    assert summary["commission"] == "-1.60000000"


def test_gross_scenario_has_no_cost_at_all() -> None:
    intent = entry(at(2), Side.BUY, "99.00", target="102.00")
    outcome = run(market_case(), {at(2): once(intent)}, instrument=costly(), scenario=GROSS)
    (trade,) = outcome.trades
    assert (trade.entry_price, trade.volume, trade.net_pnl) == (D("100.00"), D("1.00"), D("2.0000"))
    assert (trade.commission, trade.spread_cost, trade.slippage_cost, trade.swap) == (D(0), D(0), D(0), D(0))


def test_stop_wins_when_stop_and_target_are_both_touched_in_one_bar() -> None:
    bars = rows(FLAT, FLAT, FLAT, ("100.00", "101.50", "98.50", "100.00", 0), FLAT)
    intent = entry(at(2), Side.BUY, "99.00", target="101.00")
    outcome = run(bars, {at(2): once(intent)})
    (trade,) = outcome.trades
    assert (trade.exit_reason, trade.exit_price) == ("STOP", D("99.00"))
    assert trade.net_pnl / trade.risk_money == -1
    assert outcome.execution_counts["gap_fills"] == 0  # stop touché dans la barre, pas franchi à l'ouverture


def test_gap_through_the_stop_fills_at_the_open_with_slippage() -> None:
    bars = rows(FLAT, FLAT, FLAT, ("98.50", "98.60", "98.40", "98.50", 0), FLAT)
    intent = entry(at(2), Side.BUY, "99.00")
    outcome = run(bars, {at(2): once(intent)}, instrument=parameters(slippage_points="5"))
    (trade,) = outcome.trades
    assert trade.entry_price == D("100.05")
    assert (trade.exit_reason, trade.exit_price) == ("STOP", D("98.45"))  # pire que le stop : ouverture - glissement
    assert trade.net_pnl / trade.risk_money < -1
    assert outcome.execution_counts == {"gap_fills": 1, "fills_after_data_gap": 0, "liquidity_capped_fills": 0}


def test_sell_stop_is_triggered_by_the_ask_so_a_wider_spread_stops_earlier() -> None:
    bars = rows(FLAT, FLAT, FLAT, ("100.00", "100.85", "99.90", "100.00", 20), FLAT)
    intent = entry(at(2), Side.SELL, "101.00")

    def play(scenario: ScenarioCosts) -> RunOutcome:
        return run(
            bars, {at(3): once(intent.model_copy(update={"created_at": at(3), "expires_at": at(4)}))}, scenario=scenario
        )

    realistic, gross = play(REALISTIC), play(GROSS)
    assert realistic.trades[0].exit_reason == "STOP"  # 100,85 + 0,20 >= 101
    assert gross.trades[0].exit_reason == "END_OF_DATA"
    assert realistic.trades[0].spread_cost > 0  # payé à la sortie d'une vente


# --- ordres en attente --------------------------------------------------------------------------------------------


def test_buy_limit_needs_the_ask_to_reach_the_price() -> None:
    bars = rows(FLAT, FLAT, ("100.00", "100.10", "99.40", "99.80", 20), FLAT)
    limit = entry(at(2), Side.BUY, "99.00", order_type=OrderType.LIMIT, price="99.50")
    realistic = run(bars, {at(2): once(limit)})
    gross = run(bars, {at(2): once(limit)}, scenario=GROSS)
    assert not realistic.trades and "EXPIRED" not in kinds(realistic)  # annulé à la fin des données
    assert "CANCELLED" in kinds(realistic)
    assert gross.trades[0].entry_price == D("99.50")  # au prix demandé, sans amélioration


def low_at(price: str, spread: int = 0) -> tuple[str, str, str, str, int]:
    return ("100.00", "100.10", price, "100.00", spread)


def high_at(price: str) -> tuple[str, str, str, str, int]:
    return ("100.00", price, "99.90", "100.00", 0)


BUY_LIMIT: dict[str, Any] = {"order_type": OrderType.LIMIT, "price": "99.50", "pending": 3 * H1}
SELL_LIMIT: dict[str, Any] = {"order_type": OrderType.LIMIT, "price": "100.50", "pending": 3 * H1}


@pytest.mark.parametrize(
    ("side", "stop", "order", "touching", "through"),
    [
        (Side.BUY, "99.00", BUY_LIMIT, low_at("99.50"), low_at("99.49")),
        (Side.BUY, "99.00", BUY_LIMIT, low_at("99.40", 10), low_at("99.39", 10)),  # le vendeur : bas + 0,10
        (Side.SELL, "101.00", SELL_LIMIT, high_at("100.50"), high_at("100.51")),
    ],
)
def test_a_touched_limit_is_not_filled_one_tick_through_is(
    side: Side, stop: str, order: dict[str, Any], touching: Any, through: Any
) -> None:
    limit = entry(at(2), side, stop, **order)
    touched = run(rows(FLAT, FLAT, touching, FLAT, FLAT, FLAT, FLAT), {at(2): once(limit)})
    assert not touched.trades and kinds(touched) == ["PLACED", "EXPIRED"]
    filled = run(rows(FLAT, FLAT, touching, through, FLAT, FLAT), {at(2): once(limit)})
    assert [(t.entry_price, t.opened_at) for t in filled.trades] == [(limit.entry_price, at(3))]


def test_the_tick_is_the_instrument_tick_not_its_point() -> None:
    bars = rows(FLAT, FLAT, low_at("99.49"), low_at("99.45"), FLAT)
    limit = entry(at(2), Side.BUY, "99.00", **BUY_LIMIT)
    outcome = run(bars, {at(2): once(limit)}, instrument=parameters(tick_size="0.05", tick_value="0.05"))
    assert [t.opened_at for t in outcome.trades] == [at(3)]


def test_limit_orders_report_their_fill_rate_and_what_was_missed() -> None:
    """Quatre ordres limite : exécuté, seulement touché, jamais approché, traversé mais refusé faute de volume. Un ordre
    stop échu, lui, ne compte pas."""
    orders = [
        entry(at(2), Side.BUY, "99.00", **BUY_LIMIT),
        entry(at(2), Side.BUY, "98.00", **{**BUY_LIMIT, "price": "99.40"}),
        entry(at(2), Side.BUY, "97.00", **{**BUY_LIMIT, "price": "98.00"}),
        entry(at(2), Side.BUY, "1.00", **{**BUY_LIMIT, "price": "99.45"}, risk="0.0001"),
        entry(at(2), Side.BUY, "99.00", order_type=OrderType.STOP, price="105.00", pending=3 * H1),
    ]
    outcome = run(rows(FLAT, FLAT, low_at("99.40"), FLAT, FLAT, FLAT, FLAT), {at(2): once(*orders)})
    assert outcome.limit_counts == {"placed": 4, "filled": 1, "refused": 1, "missed": 2, "missed_touched": 1}
    assert summarize(outcome)["limit_orders"] == {
        "fill_rule": "ONE_TICK_THROUGH",
        "fill_rate": 0.25,
        **outcome.limit_counts,
    }


def test_orders_cancelled_or_open_at_the_end_are_missed_too() -> None:
    order = entry(at(2), Side.BUY, "98.00", order_type=OrderType.LIMIT, price="99.00", pending=10 * H1)

    def cancel(view: MarketView, book: BookView) -> Sequence[Action]:
        return (manage(view.now, ManagementAction.CANCEL_PENDING, ticket=book.pending[0].ticket),)

    expected = {"placed": 1, "filled": 0, "refused": 0, "missed": 1, "missed_touched": 0}
    assert run(flat_bars(4), {at(2): once(order)}).limit_counts == expected
    assert run(flat_bars(6), {at(2): once(order), at(3): cancel}).limit_counts == expected


def test_a_run_without_limit_orders_reports_nothing_about_them() -> None:
    """Le résultat d'une stratégie au marché, ou à ordres stop, reste mot pour mot celui d'avant."""
    stop = entry(at(2), Side.BUY, "99.00", order_type=OrderType.STOP, price="100.50")
    for action in (entry(at(2), Side.BUY, "99.00"), stop):
        outcome = run(rows(FLAT, FLAT, high_at("100.50"), FLAT), {at(2): once(action)})
        assert outcome.trades and not outcome.limit_counts and "limit_orders" not in summarize(outcome)


def test_a_pending_fill_can_be_stopped_in_its_bar_but_never_reach_its_target_there() -> None:
    target_bar = ("100.00", "100.60", "99.40", "100.00", 0)
    stop_bar = ("100.00", "100.60", "98.90", "100.00", 0)
    after = ("100.60", "100.70", "100.50", "100.60", 0)
    limit = entry(at(2), Side.BUY, "99.00", target="100.50", order_type=OrderType.LIMIT, price="99.50")
    held = run(rows(FLAT, FLAT, target_bar, after), {at(2): once(limit)})
    assert [(t.exit_reason, t.closed_at) for t in held.trades] == [("TARGET", at(4))]
    stopped = run(rows(FLAT, FLAT, stop_bar, after), {at(2): once(limit)})
    assert [(t.exit_reason, t.closed_at) for t in stopped.trades] == [("STOP", at(3))]


def reached(side: Side, level: str, spread: int = 0) -> tuple[str, str, str, str, int]:
    """Barre dont l'extrême favorable au gain est ``level``, en cours acheteur."""
    high, low = (level, "99.90") if side is Side.BUY else ("100.10", level)
    return ("100.00", high, low, "100.00", spread)


@pytest.mark.parametrize(
    ("side", "target", "touched", "through", "spread"),
    [
        (Side.BUY, "101.00", "101.00", "101.01", 0),
        (Side.BUY, "101.00", "101.00", "101.01", 5),  # un achat se ferme au cours acheteur : le spread n'y compte pas
        (Side.SELL, "99.00", "99.00", "98.99", 0),
        (Side.SELL, "99.00", "98.95", "98.94", 5),  # une vente se ferme au cours vendeur
    ],
)
def test_a_touched_target_is_not_filled_one_tick_through_is(
    side: Side, target: str, touched: str, through: str, spread: int
) -> None:
    intent = entry(at(2), side, "98.00" if side is Side.BUY else "102.00", target=target)

    def exits(level: str, rule: TargetRule) -> list[tuple[str, Decimal]]:
        bars = rows(FLAT, FLAT, FLAT, reached(side, level, spread), FLAT)
        return [(t.exit_reason, t.exit_price) for t in run(bars, {at(2): once(intent)}, target_rule=rule).trades]

    won = [("TARGET", D(target))]  # au prix demandé, sans amélioration
    assert exits(touched, "TOUCH") == won
    assert [reason for reason, _ in exits(touched, "ONE_TICK_THROUGH")] == ["END_OF_DATA"]
    assert exits(through, "ONE_TICK_THROUGH") == exits(through, "TOUCH") == won


def test_the_target_tick_is_the_instrument_tick_not_its_point() -> None:
    intent = entry(at(2), Side.BUY, "98.00", target="101.00")
    coarse = parameters(tick_size="0.05", tick_value="0.05")
    for level, reason in (("101.04", "END_OF_DATA"), ("101.05", "TARGET")):
        bars = rows(FLAT, FLAT, FLAT, reached(Side.BUY, level), FLAT)
        (trade,) = run(bars, {at(2): once(intent)}, instrument=coarse, target_rule="ONE_TICK_THROUGH").trades
        assert trade.exit_reason == reason


def test_a_missed_target_leaves_the_position_to_its_stop() -> None:
    """Ce que la règle change vraiment : le gain compté au simple contact peut devenir une perte."""
    intent = entry(at(2), Side.BUY, "99.00", target="101.00")
    bars = rows(FLAT, FLAT, FLAT, reached(Side.BUY, "101.00"), ("100.00", "100.10", "98.90", "99.00", 0), FLAT)
    found = [run(bars, {at(2): once(intent)}, target_rule=r).trades[0] for r in ("TOUCH", "ONE_TICK_THROUGH")]
    assert [(t.exit_reason, t.net_pnl > 0) for t in found] == [("TARGET", True), ("STOP", False)]


def test_a_stop_in_the_bar_that_passes_the_target_still_comes_first() -> None:
    intent = entry(at(2), Side.BUY, "99.00", target="101.00")
    bars = rows(FLAT, FLAT, FLAT, ("100.00", "101.50", "98.90", "100.00", 0), FLAT)
    (trade,) = run(bars, {at(2): once(intent)}, target_rule="ONE_TICK_THROUGH").trades
    assert trade.exit_reason == "STOP"


def test_an_unknown_target_rule_is_refused() -> None:
    with pytest.raises(BacktestError, match="objectif"):
        run(flat_bars(3), {}, target_rule=cast(TargetRule, "CLOSE"))


def test_buy_stop_gap_fills_at_the_open_plus_spread_and_slippage() -> None:
    bars = rows(FLAT, FLAT, ("101.00", "101.20", "100.90", "101.10", 10), FLAT)
    order = entry(at(2), Side.BUY, "99.00", order_type=OrderType.STOP, price="100.50")
    outcome = run(bars, {at(2): once(order)}, instrument=parameters(slippage_points="3"))
    assert outcome.trades[0].entry_price == D("101.13")  # 101,00 + 0,10 + 0,03
    assert outcome.execution_counts["gap_fills"] == 1


def test_pending_orders_expire_and_a_command_expires_before_placement() -> None:
    order = entry(at(2), Side.BUY, "98.00", order_type=OrderType.LIMIT, price="99.00", pending=H1)
    outcome = run(flat_bars(8), {at(2): once(order)})
    assert kinds(outcome) == ["PLACED", "EXPIRED"]
    late = entry(at(2), Side.BUY, "98.00", order_type=OrderType.LIMIT, price="99.00")
    gap = flat_bars(2) + flat_bars(3, start=MONDAY + 5 * H1)  # aucune barre de 2 h à 5 h
    outcome = run(gap, {at(2): once(late)})
    assert [(e.kind, e.detail) for e in outcome.events] == [("EXPIRED", "commande échue avant placement")]


def test_pending_price_on_the_wrong_side_or_too_close_is_refused() -> None:
    wrong = entry(at(2), Side.BUY, "98.00", order_type=OrderType.STOP, price="99.50")  # stop sous le prix
    close = entry(at(2), Side.BUY, "99.00", order_type=OrderType.LIMIT, price="99.80")
    outcome = run(flat_bars(5), {at(2): once(wrong, close)}, instrument=parameters(stops_level_points="50"))
    assert kinds(outcome) == ["REFUSED_STOPS_LEVEL", "REFUSED_STOPS_LEVEL"]


# --- données manquantes ---------------------------------------------------------------------------------------------


def test_a_market_intent_expires_when_no_bar_arrives_in_time_and_gaps_are_reported() -> None:
    bars = flat_bars(2) + flat_bars(3, start=MONDAY + 5 * H1)
    outcome = run(bars, {at(2): once(entry(at(2), Side.BUY, "99.00"))})
    assert [(e.kind, e.detail) for e in outcome.events] == [("EXPIRED", "aucune barre avant l'échéance")]
    (gap,) = outcome.gaps
    assert (gap.after, gap.resumes, gap.missing_bars) == (at(2), at(5), 3)
    assert summarize(outcome)["missing_bars"] == 3


def test_a_position_crossing_missing_data_is_exited_at_the_next_open() -> None:
    bars = [*flat_bars(3), bar(MONDAY + 8 * H1, "97.00", "97.10", "96.90", "97.00")]
    outcome = run(bars, {at(2): once(entry(at(2), Side.BUY, "99.00"))})
    (trade,) = outcome.trades
    assert (trade.exit_reason, trade.exit_price, trade.closed_at) == ("STOP", D("97.00"), at(9))
    assert outcome.execution_counts == {"gap_fills": 1, "fills_after_data_gap": 1, "liquidity_capped_fills": 0}
    assert summarize(outcome)["execution_counts"] == outcome.execution_counts


# --- tailles, liquidité, marge, distance minimale -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("instrument", "sizing", "risk", "expected"),
    [
        (parameters(), SizingPolicy(), None, D("1.00")),
        (parameters(), SizingPolicy(), "0.05", D("2.00")),  # souhait plafonné à 2 %
        (parameters(volume_step="0.3"), SizingPolicy(), None, D("0.9")),  # arrondi vers le bas au pas
        (parameters(volume_max="0.25"), SizingPolicy(), None, D("0.25")),
        (parameters(), SizingPolicy(sizing_capital_cap=D(50)), None, D("0.50")),  # capital de dimensionnement plafonné
    ],
)
def test_volume_follows_fixed_risk_floor_to_step_and_caps(
    instrument: InstrumentParameters, sizing: SizingPolicy, risk: str | None, expected: Decimal
) -> None:
    outcome = run(
        flat_bars(5), {at(2): once(entry(at(2), Side.BUY, "99.00", risk=risk))}, instrument=instrument, sizing=sizing
    )
    assert outcome.trades[0].volume == expected


@pytest.mark.parametrize(
    ("instrument", "kind"),
    [
        (parameters(volume_min="2"), "REFUSED_MIN_VOLUME"),
        (parameters(margin_rate="0.9"), "REFUSED_MARGIN"),  # 90 de marge > 50 % de 100
        (parameters(stops_level_points="150"), "REFUSED_STOPS_LEVEL"),
        (parameters(liquidity_lots_per_fill="0.001"), "REFUSED_LIQUIDITY"),
    ],
)
def test_instrument_constraints_refuse_the_entry(instrument: InstrumentParameters, kind: str) -> None:
    outcome = run(flat_bars(5), {at(2): once(entry(at(2), Side.BUY, "99.00"))}, instrument=instrument)
    assert kinds(outcome) == [kind] and not outcome.trades


def test_liquidity_gives_a_partial_fill_and_the_rest_is_cancelled() -> None:
    outcome = run(
        flat_bars(5),
        {at(2): once(entry(at(2), Side.BUY, "99.00"))},
        instrument=parameters(liquidity_lots_per_fill="0.4"),
    )
    assert kinds(outcome)[0] == "PARTIALLY_FILLED"
    (trade,) = outcome.trades
    assert (trade.requested_volume, trade.volume, trade.partial_fill) == (D("1.00"), D("0.40"), True)
    assert summarize(outcome)["partial_fills"] == 1
    assert outcome.execution_counts["liquidity_capped_fills"] == 1


def test_margin_counts_open_positions() -> None:
    first = entry(at(2), Side.BUY, "99.00")
    second = entry(at(3), Side.BUY, "99.00")
    outcome = run(flat_bars(6), {at(2): once(first), at(3): once(second)}, instrument=parameters(margin_rate="0.3"))
    assert kinds(outcome)[:2] == ["FILLED", "REFUSED_MARGIN"]  # 30 + 30 > 50


# --- gestion : stops jamais élargis, fermetures ----------------------------------------------------------------------


def test_a_stop_is_never_widened_and_a_tightened_stop_is_used() -> None:
    bars = flat_bars(4) + rows(("100.00", "100.10", "99.40", "99.50", 0), start_index=4)

    def widen(view: MarketView, book: BookView) -> Sequence[Action]:
        ticket = book.positions[0].ticket
        return (
            manage(view.now, ManagementAction.MOVE_STOP, ticket=ticket, stop="98.50"),
            manage(view.now, ManagementAction.MOVE_STOP, ticket=ticket, stop="99.60"),
        )

    outcome = run(bars, {at(2): once(entry(at(2), Side.BUY, "99.00")), at(4): widen})
    assert kinds(outcome) == ["FILLED", "REFUSED_STOP_WIDENING", "STOP_MOVED"]
    (trade,) = outcome.trades
    assert (trade.exit_reason, trade.exit_price, trade.initial_stop) == ("STOP", D("99.60"), D("99.00"))


def test_partial_then_full_close_at_the_next_open_count_as_one_trade() -> None:
    def partial(view: MarketView, book: BookView) -> Sequence[Action]:
        return (manage(view.now, ManagementAction.PARTIAL_CLOSE, ticket=book.positions[0].ticket, volume="0.4"),)

    def close(view: MarketView, book: BookView) -> Sequence[Action]:
        return (manage(view.now, ManagementAction.CLOSE, ticket=book.positions[0].ticket),)

    script = {at(2): once(entry(at(2), Side.BUY, "99.00")), at(3): partial, at(4): close}
    outcome = run(flat_bars(7), script)
    assert [(t.exit_reason, t.volume, t.closed_at) for t in outcome.trades] == [
        ("PARTIAL_CLOSE", D("0.4"), at(3)),
        ("CLOSE", D("0.60"), at(4)),
    ]
    assert sum(t.risk_money for t in outcome.trades) == D("1.0000")
    assert trade_count(outcome) == 1


def test_cancel_pending_and_unknown_tickets() -> None:
    order = entry(at(2), Side.BUY, "98.00", order_type=OrderType.LIMIT, price="99.00")

    def cancel(view: MarketView, book: BookView) -> Sequence[Action]:
        return (
            manage(view.now, ManagementAction.CANCEL_PENDING, ticket=book.pending[0].ticket),
            manage(view.now, ManagementAction.CLOSE, ticket=99),
        )

    outcome = run(flat_bars(6), {at(2): once(order), at(3): cancel})
    assert kinds(outcome) == ["PLACED", "CANCELLED", "REFUSED_INVALID"]


# --- swaps ----------------------------------------------------------------------------------------------------------


def test_swaps_are_charged_each_weekday_night_and_tripled_on_the_declared_day() -> None:
    bars = flat_bars(75)  # du lundi 0 h au jeudi 3 h
    instrument = parameters(swap_long_points="-10")
    script = {at(2): once(entry(at(2), Side.BUY, "90.00"))}
    outcome = run(bars, script, instrument=instrument)
    (trade,) = outcome.trades
    assert trade.volume == D("0.10")
    assert trade.swap == D("-0.0500")  # lundi, mardi, mercredi triple : 5 nuits × 0,10 × 0,1 lot
    stressed = run(bars, script, instrument=instrument, scenario=ScenarioCosts("COST_MARKUP", D(1), D("0.25")))
    assert stressed.trades[0].swap == D("-0.0625")


def test_no_swap_on_saturday_and_sunday_nights_and_credits_are_reduced_under_markup() -> None:
    friday = MONDAY + timedelta(days=4)
    bars = flat_bars(80, start=friday)  # du vendredi 0 h au dimanche 8 h ... jusqu'au lundi
    instrument = parameters(swap_long_points="10")
    script = {friday + 2 * H1: once(entry(friday + 2 * H1, Side.BUY, "90.00"))}
    outcome = run(bars, script, instrument=instrument)
    assert outcome.trades[0].swap == D("0.0100")  # vendredi seulement ; ni samedi ni dimanche ; pas de triple
    stressed = run(bars, script, instrument=instrument, scenario=ScenarioCosts("COST_MARKUP", D(1), D("0.25")))
    assert stressed.trades[0].swap == D("0.007500")


# --- fin des données, équité ------------------------------------------------------------------------------------------


def test_end_of_data_closes_positions_and_cancels_orders_separately() -> None:
    order = entry(at(2), Side.BUY, "98.00", order_type=OrderType.LIMIT, price="99.00", pending=10 * H1)
    outcome = run(flat_bars(4), {at(2): once(entry(at(2), Side.BUY, "99.00"), order)})
    assert [t.exit_reason for t in outcome.trades] == ["END_OF_DATA"]
    assert kinds(outcome)[-1] == "CANCELLED"
    assert summarize(outcome)["end_of_data_closes"] == 1


def test_equity_drawdown_is_marked_at_closes() -> None:
    bars = rows(FLAT, FLAT, FLAT, ("99.50", "99.60", "99.40", "99.50", 0), ("99.50", "99.60", "98.90", "99.00", 0))
    outcome = run(bars, {at(2): once(entry(at(2), Side.BUY, "99.00"))})
    assert outcome.max_equity_drawdown == D("1.0000")
    assert outcome.max_equity_drawdown_fraction == D("0.01")


# --- intentions refusées ----------------------------------------------------------------------------------------------


def test_intents_must_be_backtest_demo_simulated_and_inside_the_window() -> None:
    wrong_account = entry(at(2), Side.BUY, "99.00", account_ref="sim-other")
    unknown_symbol = entry(at(2), Side.BUY, "99.00", symbol="OTHER")
    outcome = run(flat_bars(5), {at(2): once(wrong_account, unknown_symbol)})
    assert kinds(outcome) == ["REFUSED_INVALID", "REFUSED_INVALID"]
    early = run(flat_bars(5), {at(2): once(entry(at(2), Side.BUY, "99.00"))}, trading_start=at(3))
    assert kinds(early) == ["REFUSED_OUTSIDE_WINDOW"]


def test_misdated_duplicated_or_foreign_intents_stop_the_run() -> None:
    backdated = entry(at(1), Side.BUY, "99.00")
    with pytest.raises(LookAheadError):
        run(flat_bars(5), {at(2): once(backdated)})
    twice = entry(at(2), Side.BUY, "99.00")
    with pytest.raises(BacktestError, match="deux fois"):
        run(flat_bars(5), {at(2): once(twice), at(3): once(twice)})
    foreign = entry(at(2), Side.BUY, "99.00", source=REF.model_copy(update={"strategy_id": "other"}))
    with pytest.raises(BacktestError, match="autre référence"):
        run(flat_bars(5), {at(2): once(foreign)})


def test_engine_refuses_missing_parameters_or_timeframes() -> None:
    with pytest.raises(BacktestError, match="paramètres"):
        BacktestEngine(series_of(flat_bars(3)), {}, execution_timeframe="H1", target_rule="TOUCH")
    with pytest.raises(BacktestError, match="unité d'exécution"):
        BacktestEngine(series_of(flat_bars(3)), {"TEST": parameters()}, execution_timeframe="M15", target_rule="TOUCH")
    engine = BacktestEngine(
        series_of(flat_bars(3)), {"TEST": parameters()}, execution_timeframe="H1", target_rule="TOUCH"
    )
    with pytest.raises(BacktestError, match="D1"):
        engine.run(Scripted({}, extra=("D1",)), scenario=REALISTIC, sizing=SizingPolicy())


@pytest.mark.parametrize(
    "changes",
    [
        {"initial_capital": D(0)},
        {"default_risk_fraction": D("0.03")},
        {"max_margin_fraction": D("0.6")},
        {"sizing_capital_cap": D(0)},
    ],
)
def test_sizing_policy_bounds(changes: dict[str, Decimal]) -> None:
    with pytest.raises(BacktestError):
        SizingPolicy(**changes)
