"""Simulation des ordres de recette sur le faux terminal, côté lecture (parcours C, premier incrément).

Des ticks synthétiques entrent dans ``FakeBroker`` ; les barres en sortent par le chemin du connecteur
(``bars_range``, puis ``translate.bars``) ; le plan de recette décide sur ces barres. **Rien n'est envoyé** : le
passage des intentions par le jugement, les deux moteurs, la signature et l'envoi se fera sur le banc de parcours du
chantier 1, après sa fusion. Tout est ``SIMULATED`` : aucune valeur ni aucun nom XM, aucune mesure, aucun gain.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from itertools import pairwise

import pytest

from tests.fake_broker_support import FX, START, make_broker
from traderia.core.contracts import Bar, DataOrigin, Side, Tick, TradeIntent, TradingMode
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import FixedClock
from traderia.mt5 import translate
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.timestamps import TimestampConvention, TimestampNormalizer
from traderia.strategies import AcceptanceOrders, AcceptancePlan, IntentContext

pytestmark = pytest.mark.unit

D = Decimal
M15 = timedelta(minutes=15)
BARS = 96  # une journée de barres M15
ACCOUNT = "sim-lab"
OFFSETS = (timedelta(0), timedelta(minutes=3), timedelta(minutes=7), timedelta(minutes=14))
SIM = IntentContext(ACCOUNT, TradingMode.DEMO, DataOrigin.SIMULATED)


@dataclass
class Book:
    def has_exposure(self, symbol: str) -> bool:
        return False


@dataclass
class View:
    now: datetime
    series: tuple[Bar, ...]

    @property
    def symbols(self) -> tuple[str, ...]:
        return (FX,)

    def bars(self, symbol: str, timeframe: Timeframe, count: int | None = None) -> tuple[Bar, ...]:
        closed = tuple(b for b in self.series if b.open_time_utc + M15 <= self.now)
        return closed if count is None else closed[-count:]

    def quote(self, symbol: str) -> Tick | None:
        """Les ordres de recette ne lisent aucune cotation : leurs niveaux sont fixés par le plan."""
        return None


def feed(broker: FakeBroker) -> None:
    """Quatre ticks par barre, en cent-millièmes entiers ; écart fixe de 10 points."""
    state, price = 20270104, 110_000
    for i in range(BARS):
        for offset in OFFSETS:
            state = (1_103_515_245 * state + 12_345) % 2**31
            price += (state >> 16) % 61 - 30
            bid = D(price).scaleb(-5)
            moment = START + M15 * i + offset
            broker.push_tick(FX, bid, bid + D("0.00010"), time_msc=int(moment.timestamp() * 1000))


def read_bars(broker: FakeBroker) -> tuple[Bar, ...]:
    """Le chemin du connecteur : colonnes du terminal, puis contrats ``Bar`` en UTC."""
    columns = broker.bars_range(FX, "M15", int(START.timestamp()), int((START + M15 * BARS).timestamp()))
    return translate.bars(
        columns,
        symbol=FX,
        timeframe="M15",
        source=broker,
        mode=TradingMode.DEMO,
        account_ref=ACCOUNT,
        normalizer=TimestampNormalizer(ACCOUNT, TimestampConvention.UTC),
    )


def plan() -> AcceptancePlan:
    return AcceptancePlan(
        version="1.0.0",
        symbol=FX,
        timeframe="M15",
        start=START + M15 * 12,
        end=START + M15 * 84,
        every_bars=4,
        side_rule="ALTERNATE",
        lookback=8,
        stop_ranges=D(2),
        target_ranges=D("1.5"),
    )


def decide(series: tuple[Bar, ...], orders: AcceptanceOrders) -> list[TradeIntent]:
    found: list[TradeIntent] = []
    for b in series:
        found += orders.on_bar(View(b.open_time_utc + M15, series), Book())
    return found


@pytest.fixture
def broker() -> FakeBroker:
    broker = make_broker(FixedClock(START))
    feed(broker)
    return broker


def test_the_fake_terminal_serves_the_synthetic_bars_as_simulated(broker: FakeBroker) -> None:
    series = read_bars(broker)
    assert len(series) == BARS
    assert [b.open_time_utc for b in series] == [START + M15 * i for i in range(BARS)]
    assert {(b.data_origin, b.symbol, b.timeframe) for b in series} == {(DataOrigin.SIMULATED, FX, "M15")}
    assert all(b.tick_volume == len(OFFSETS) and b.low <= min(b.open, b.close) for b in series)


def test_the_plan_decides_on_the_fake_terminal_bars_at_its_slots_only(broker: FakeBroker) -> None:
    p = plan()
    intents = decide(read_bars(broker), AcceptanceOrders(p, SIM))
    # Barres de décision ouvertes à l'heure pleine : clôtures à h 15, de 11 h 15 à 4 h 15 le lendemain.
    assert [i.created_at for i in intents] == [START + M15 * (13 + 4 * k) for k in range(18)]
    assert all(p.start <= i.created_at < p.end for i in intents)
    sides = [i.side for i in intents]
    assert all(a is not b for a, b in pairwise(sides)) and set(sides) == {Side.BUY, Side.SELL}
    assert all(i.data_origin is DataOrigin.SIMULATED and i.symbol == FX for i in intents)


def test_planned_stops_respect_the_symbol_minimum_distance(broker: FakeBroker) -> None:
    """Le stop serveur de chaque intention est au-delà de la distance minimale du symbole fictif."""
    info = broker.symbol_info(FX)
    minimum = info.point * info.stops_level_points
    series = read_bars(broker)
    by_close = {b.open_time_utc + M15: b.close for b in series}
    intents = decide(series, AcceptanceOrders(plan(), SIM))
    assert intents
    for i in intents:
        assert i.take_profit is not None
        close = by_close[i.created_at]
        assert abs(close - i.stop_loss) > minimum and abs(i.take_profit - close) > minimum
        assert i.stop_loss == i.stop_loss.quantize(info.point) and i.take_profit == i.take_profit.quantize(info.point)


def test_this_increment_sends_nothing(broker: FakeBroker) -> None:
    decide(read_bars(broker), AcceptanceOrders(plan(), SIM))
    assert broker.send_count == 0
    assert broker.positions() == ()


def test_two_reads_of_the_same_terminal_give_the_same_orders() -> None:
    runs = []
    for _ in range(2):
        broker = make_broker(FixedClock(START))
        feed(broker)
        runs.append(decide(read_bars(broker), AcceptanceOrders(plan(), SIM)))
    assert runs[0] and runs[0] == runs[1]
