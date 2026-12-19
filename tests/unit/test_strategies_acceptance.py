"""Ordres de recette technique (protocole 1.11, parcours C) : un plan fixé d'avance, jamais une stratégie.

Données fictives, provenance SIMULATED. Ces tests sont techniques : ils n'affirment aucun avantage, et les ordres de
recette ne sont jamais présentés comme rentables ni comme une mesure XM.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Context, Decimal, localcontext
from typing import Any

import pytest

from traderia.core.contracts import (
    Approach,
    Bar,
    DataOrigin,
    OrderType,
    Side,
    StrategyHorizon,
    Tick,
    TradeIntent,
    TradingMode,
    ValidationStatus,
)
from traderia.core.contracts.market import Timeframe
from traderia.strategies import (
    ACCEPTANCE_STRATEGY_ID,
    STRATEGIES,
    AcceptanceOrders,
    AcceptancePlan,
    AcceptancePlanError,
    CompositionError,
    IntentContext,
    StrategyDataError,
)

pytestmark = pytest.mark.unit

D = Decimal
M15 = timedelta(minutes=15)
SYMBOL = "SIMFX"
MONDAY = datetime(2027, 1, 4, tzinfo=UTC)
SIM = IntentContext("sim-lab", TradingMode.DEMO, DataOrigin.SIMULATED)


@dataclass
class Book:
    exposed: frozenset[str] = frozenset()

    def has_exposure(self, symbol: str) -> bool:
        return symbol in self.exposed


@dataclass
class View:
    """Lecteur minimal : barres closes à ``now``, de la plus ancienne à la plus récente."""

    now: datetime
    series: dict[tuple[str, Timeframe], Sequence[Bar]]
    symbols: tuple[str, ...] = (SYMBOL,)

    def bars(self, symbol: str, timeframe: Timeframe, count: int | None = None) -> tuple[Bar, ...]:
        closed = tuple(b for b in self.series[symbol, timeframe] if b.open_time_utc + M15 <= self.now)
        return closed if count is None else closed[-count:]

    def quote(self, symbol: str) -> Tick | None:
        """Les ordres de recette ne lisent aucune cotation : leurs niveaux sont fixés par le plan."""
        return None


def bars(
    count: int, *, seed: int = 20270104, symbol: str = SYMBOL, origin: DataOrigin = DataOrigin.SIMULATED
) -> list[Bar]:
    """Barres M15 continues, en cent-millièmes entiers (suite d'entiers : identiques sur toute machine)."""
    state, price, found = seed, 110_000, []
    for i in range(count):
        points = [price]
        for _ in range(3):
            state = (1_103_515_245 * state + 12_345) % 2**31
            points.append(points[-1] + (state >> 16) % 21 - 10)
        price = points[-1]
        values = [D(p).scaleb(-5) for p in points]
        found.append(
            Bar(
                account_ref="sim-lab",
                symbol=symbol,
                timeframe="M15",
                open_time_utc=MONDAY + M15 * i,
                open=values[0],
                high=max(values),
                low=min(values),
                close=values[-1],
                tick_volume=4,
                spread_points=10,
                data_origin=origin,
            )
        )
    return found


def plan(**over: Any) -> AcceptancePlan:
    base: dict[str, Any] = {
        "version": "1.0.0",
        "symbol": SYMBOL,
        "timeframe": "M15",
        "start": MONDAY + M15 * 12,
        "end": MONDAY + M15 * 60,
        "every_bars": 4,
        "side_rule": "ALTERNATE",
        "lookback": 8,
        "stop_ranges": D(2),
        "target_ranges": D("1.5"),
    }
    base.update(over)
    return AcceptancePlan(**base)


def run(
    orders: AcceptanceOrders, series: list[Bar], *, exposed_at: frozenset[datetime] = frozenset()
) -> list[TradeIntent]:
    """Chaque clôture de barre, dans l'ordre ; le symbole est exposé aux instants donnés."""
    found: list[TradeIntent] = []
    for b in series:
        now = b.open_time_utc + M15
        book = Book(frozenset({SYMBOL}) if now in exposed_at else frozenset())
        found += orders.on_bar(View(now, {(SYMBOL, "M15"): series}), book)
    return found


# --- ce qu'est un ordre de recette ----------------------------------------------------------------------------------


def test_every_intent_is_a_demo_acceptance_order_with_stop_and_target_and_no_size() -> None:
    intents = run(AcceptanceOrders(plan(), SIM), bars(80))
    assert intents
    for i in intents:
        assert i.source.approach is Approach.ACCEPTANCE_TEST
        assert i.source.strategy_id == ACCEPTANCE_STRATEGY_ID
        assert i.source.declared_status is ValidationStatus.DRAFT
        assert i.source.horizon is StrategyHorizon.SCALP
        assert (i.mode, i.data_origin, i.account_ref) == (TradingMode.DEMO, DataOrigin.SIMULATED, "sim-lab")
        assert i.order_type is OrderType.MARKET and i.entry_price is None
        assert i.take_profit is not None and i.requested_risk_fraction is None
        assert (i.stop_loss < i.take_profit) == (i.side is Side.BUY)
        assert i.expires_at == i.created_at + M15
        assert "recette" in i.rationale


def test_it_is_not_a_library_strategy() -> None:
    assert ACCEPTANCE_STRATEGY_ID not in STRATEGIES


def test_real_mode_is_impossible() -> None:
    with pytest.raises(CompositionError, match="ADR 0026"):
        IntentContext("real-a", TradingMode.REAL, DataOrigin.XM_REAL)


# --- le plan fixe tout d'avance --------------------------------------------------------------------------------------


def test_orders_fall_exactly_on_the_planned_slots_inside_the_window() -> None:
    p = plan()
    series = bars(80)
    moments = [i.created_at for i in run(AcceptanceOrders(p, SIM), series)]
    expected = [
        b.open_time_utc + M15
        for b in series
        if p.start <= b.open_time_utc + M15 < p.end
        and ((b.open_time_utc - datetime(1970, 1, 1, tzinfo=UTC)) // M15) % p.every_bars == 0
    ]
    assert moments == expected
    assert len(moments) == 12  # 48 barres de fenêtre, un créneau toutes les 4


@pytest.mark.parametrize(("rule", "sides"), [("BUY", {Side.BUY}), ("SELL", {Side.SELL})])
def test_a_fixed_side_rule_gives_a_single_side(rule: str, sides: set[Side]) -> None:
    assert {i.side for i in run(AcceptanceOrders(plan(side_rule=rule), SIM), bars(80))} == sides


def test_alternate_follows_the_slot_number_not_the_previous_order() -> None:
    p = plan()
    intents = run(AcceptanceOrders(p, SIM), bars(80))
    for i in intents:
        slot = p.slot(i.created_at)
        assert slot is not None
        assert i.side is (Side.BUY if slot % 2 == 0 else Side.SELL)
    assert {i.side for i in intents} == {Side.BUY, Side.SELL}
    # Un créneau sauté (symbole exposé) ne décale pas le sens des suivants.
    skipped = run(AcceptanceOrders(p, SIM), bars(80), exposed_at=frozenset({intents[0].created_at}))
    assert [(i.created_at, i.side) for i in skipped] == [(i.created_at, i.side) for i in intents[1:]]


def test_no_order_reads_the_price_direction() -> None:
    """Deux chemins de prix différents : mêmes instants, mêmes sens. Aucun signal de marché."""
    first = run(AcceptanceOrders(plan(), SIM), bars(80, seed=1))
    second = run(AcceptanceOrders(plan(), SIM), bars(80, seed=2))
    assert [(i.created_at, i.side) for i in first] == [(i.created_at, i.side) for i in second]


def test_levels_are_ranges_of_the_previous_bars_at_the_price_precision() -> None:
    p = plan()
    series = bars(80)
    for i in run(AcceptanceOrders(p, SIM), series):
        closed = [b for b in series if b.open_time_utc + M15 <= i.created_at][-(p.lookback + 1) :]
        previous, close = closed[:-1], closed[-1].close
        width = sum((b.high - b.low for b in previous), D(0)) / len(previous)
        sign = 1 if i.side is Side.BUY else -1
        assert i.stop_loss == (close - sign * width * p.stop_ranges).quantize(D("0.00001"))
        assert i.take_profit == (close + sign * width * p.target_ranges).quantize(D("0.00001"))


# --- garde-fous de la chaîne ------------------------------------------------------------------------------------------


def test_no_entry_while_the_symbol_is_exposed() -> None:
    series = bars(80)
    planned = {i.created_at for i in run(AcceptanceOrders(plan(), SIM), series)}
    assert run(AcceptanceOrders(plan(), SIM), series, exposed_at=frozenset(planned)) == []


def test_a_late_call_never_replays_a_slot() -> None:
    p = plan()
    series = bars(80)
    orders = AcceptanceOrders(p, SIM)
    moment = run(orders, series)[0].created_at
    view: dict[tuple[str, Timeframe], Sequence[Bar]] = {(SYMBOL, "M15"): series}
    assert len(orders.on_bar(View(moment, view), Book())) == 1
    for late in (timedelta(minutes=1), M15 * 4):
        decided = orders.on_bar(View(moment + late, view), Book())
        assert all(i.created_at != moment for i in decided)
    assert orders.on_bar(View(moment + timedelta(minutes=1), view), Book()) == []


def test_a_missing_decision_bar_gives_no_order() -> None:
    series = bars(80)
    moment = run(AcceptanceOrders(plan(), SIM), series)[0].created_at
    holed = [b for b in series if b.open_time_utc + M15 != moment]
    assert AcceptanceOrders(plan(), SIM).on_bar(View(moment, {(SYMBOL, "M15"): holed}), Book()) == []


def test_flat_bars_give_no_degenerate_level() -> None:
    flat = [b.model_copy(update={"open": D(1), "high": D(1), "low": D(1), "close": D(1)}) for b in bars(80)]
    assert run(AcceptanceOrders(plan(), SIM), flat) == []


def test_only_the_planned_symbol_is_traded() -> None:
    other = bars(80, symbol="OTHERFX")
    orders = AcceptanceOrders(plan(), SIM)
    for b in other:
        now = b.open_time_utc + M15
        view = View(now, {("OTHERFX", "M15"): other}, symbols=("OTHERFX",))
        assert orders.on_bar(view, Book()) == []


def test_an_xm_demo_order_is_never_built_on_simulated_bars() -> None:
    orders = AcceptanceOrders(plan(), IntentContext("xm-demo-r", TradingMode.DEMO, DataOrigin.XM_DEMO))
    with pytest.raises(StrategyDataError):
        run(orders, bars(80))


# --- déterminisme et références -------------------------------------------------------------------------------------


def test_the_same_plan_and_bars_give_the_same_orders_whatever_the_decimal_context() -> None:
    series = bars(80)
    runs = []
    for precision in (34, 6):
        with localcontext(Context(prec=precision)):
            runs.append(run(AcceptanceOrders(plan(), SIM), series))
    assert runs[0] and runs[0] == runs[1]
    assert len({i.intent_id for i in runs[0]}) == len(runs[0])


def test_the_account_and_the_plan_enter_the_identifiers() -> None:
    series = bars(80)
    first = run(AcceptanceOrders(plan(), SIM), series)
    other_account = run(
        AcceptanceOrders(plan(), IntentContext("sim-other", TradingMode.DEMO, DataOrigin.SIMULATED)), series
    )
    other_plan = run(AcceptanceOrders(plan(stop_ranges=D(3)), SIM), series)
    assert not {i.intent_id for i in first} & {i.intent_id for i in other_account}
    assert not {i.intent_id for i in first} & {i.intent_id for i in other_plan}


def test_the_reference_binds_the_plan() -> None:
    a = AcceptanceOrders(plan(), SIM).ref
    b = AcceptanceOrders(plan(every_bars=2), SIM).ref
    c = AcceptanceOrders(plan(stop_ranges=D("2.0")), SIM).ref
    assert a.config_sha256 != b.config_sha256 and a.artifact_sha256 == b.artifact_sha256
    assert a.config_sha256 == c.config_sha256  # 2 et 2,0 : le même plan
    assert a.strategy_version == "1.0.0"


# --- validation du plan ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"version": "1.0"}, "version"),
        ({"symbol": ""}, "symbole"),
        ({"timeframe": "D1"}, "unité"),
        ({"start": datetime(2027, 1, 4)}, "UTC"),  # noqa: DTZ001 - instant sans fuseau, refusé
        ({"end": MONDAY}, "fenêtre"),
        ({"every_bars": 0}, "cadence"),
        ({"every_bars": True}, "cadence"),
        ({"side_rule": "RANDOM"}, "sens"),
        ({"lookback": 1}, "amplitude"),
        ({"stop_ranges": D(0)}, "stop"),
        ({"target_ranges": D("-1")}, "objectif"),
        ({"stop_ranges": D("NaN")}, "stop"),
    ],
)
def test_an_incoherent_plan_is_refused_with_its_reason(changes: dict[str, Any], reason: str) -> None:
    with pytest.raises(AcceptancePlanError, match=reason):
        plan(**changes)


def test_a_plan_lists_all_its_refusals_at_once() -> None:
    with pytest.raises(AcceptancePlanError) as caught:
        plan(every_bars=0, lookback=1)
    assert len(caught.value.refusals) == 2


def test_a_plan_is_immutable() -> None:
    p = plan()
    with pytest.raises(AttributeError):
        p.every_bars = 1  # type: ignore[misc]
    assert replace(p, every_bars=1).every_bars == 1
