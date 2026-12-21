"""Partie pure du producteur de stratégie en simulation (ADR 0044, amendement 1) : un pas « barres → intentions »
autour d'une stratégie existante, non réécrite.

- mêmes intentions que ``build_strategy`` puis ``on_bar`` sur les mêmes barres ;
- ``SIMULATED`` et ``DEMO`` seulement : toute autre provenance est refusée sans intention ;
- une passe par barre close, aucun rattrapage, aucune barre future ;
- livre prudent : les intentions publiées et non expirées comptent comme une exposition.

Barres fictives : ces tests n'affirment aucun avantage de marché, et aucune donnée n'est une mesure XM."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from tests.lab_backtest_support import MONDAY, bar
from tests.unit.test_strategies_execution_anchor import QuotedView, quote
from tests.unit.test_strategies_library import BREAKOUT, H1, RISING, UP, Book, hours
from traderia.core.contracts import Bar, DataOrigin, TradeIntent, TradingMode
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import FixedClock
from traderia.strategies import DeterministicStrategy, IntentContext, build_strategy
from traderia.strategies.producer import IntentProducer, ProducerError

pytestmark = pytest.mark.unit

D = Decimal
SIMULATION = IntentContext("sim-fake", TradingMode.DEMO, DataOrigin.SIMULATED)
POINTS: Mapping[str, Decimal] = {"TEST": D("0.01")}


@dataclass
class Source:
    """Jeu fictif en mémoire ; ``leak`` rend aussi les barres non closes, comme une source fautive."""

    series: dict[tuple[str, Timeframe], list[Bar]]
    origin: DataOrigin = DataOrigin.SIMULATED
    leak: bool = False
    asked: list[datetime] = field(default_factory=list)

    @property
    def data_origin(self) -> DataOrigin:
        return self.origin

    def closed_bars(self, symbol: str, timeframe: Timeframe, *, until: datetime, count: int) -> tuple[Bar, ...]:
        self.asked.append(until)
        step = H1 if timeframe == "H1" else timedelta(days=1)
        items = [b for b in self.series[symbol, timeframe] if self.leak or b.open_time_utc + step <= until]
        return tuple(items[-count:])


@dataclass
class Publisher:
    published: list[TradeIntent] = field(default_factory=list)
    failures: int = 0

    def publish(self, intent: TradeIntent) -> None:
        if self.failures:
            self.failures -= 1
            raise ConnectionError("base indisponible (test)")
        self.published.append(intent)


def spread_bars(points: int = 3) -> list[Bar]:
    return [b.model_copy(update={"spread_points": points}) for b in hours(UP)]


def source(bars: Sequence[Bar] | None = None) -> Source:
    return Source({("TEST", "H1"): list(spread_bars() if bars is None else bars), ("TEST", "D1"): list(RISING)})


def closing(item: Bar) -> datetime:
    return item.open_time_utc + H1


def strategy(context: IntentContext = SIMULATION) -> DeterministicStrategy:
    return build_strategy(BREAKOUT, context)


def producer(
    feed: Source,
    publisher: Publisher,
    clock: FixedClock,
    *,
    published: Sequence[TradeIntent] = (),
    points: Mapping[str, Decimal] = POINTS,
) -> IntentProducer:
    return IntentProducer(strategy(), feed, publisher, clock, symbols=("TEST",), points=points, published=published)


# --- mêmes intentions que la stratégie ------------------------------------------------------------------------------


def test_the_producer_publishes_exactly_what_the_strategy_decides() -> None:
    """Offre = clôture de la dernière barre, demande = offre + spread de la barre en points : la convention du
    backtest. L'intention est celle de la stratégie, champ pour champ."""
    feed, publisher = source(), Publisher()
    now = closing(feed.series["TEST", "H1"][-1])
    view = QuotedView(now, {("TEST", "H1"): spread_bars(), ("TEST", "D1"): RISING}, quote(now, "100.50", "100.53"))
    expected = list(strategy().on_bar(view, Book()))
    assert len(expected) == 1
    done = producer(feed, publisher, FixedClock(now)).step()
    assert list(done) == publisher.published == expected
    assert (expected[0].data_origin, expected[0].mode) == (DataOrigin.SIMULATED, TradingMode.DEMO)
    assert expected[0].account_ref == "sim-fake"


def test_two_producers_on_the_same_bars_publish_the_same_intents() -> None:
    first, second = Publisher(), Publisher()
    for publisher in (first, second):
        feed = source()
        producer(feed, publisher, FixedClock(closing(feed.series["TEST", "H1"][-1]))).step()
    assert first.published == second.published != []


# --- provenance et mode (règle absolue 8) ---------------------------------------------------------------------------


@pytest.mark.parametrize("origin", [DataOrigin.EXTERNAL_HISTORICAL, DataOrigin.XM_DEMO])
def test_a_source_of_another_origin_is_refused_at_once(origin: DataOrigin) -> None:
    feed, publisher = source(), Publisher()
    feed.origin = origin
    with pytest.raises(ProducerError, match="SIMULATED"):
        producer(feed, publisher, FixedClock(MONDAY))
    assert publisher.published == [] and feed.asked == []


@pytest.mark.parametrize("origin", [DataOrigin.EXTERNAL_HISTORICAL, DataOrigin.XM_DEMO])
@pytest.mark.parametrize("timeframe", ["H1", "D1"])
def test_one_bar_of_another_origin_refuses_the_pass(origin: DataOrigin, timeframe: Timeframe) -> None:
    """Une source qui se dit ``SIMULATED`` et rend une autre barre : aucune intention, jamais une exception avalée."""
    feed, publisher = source(), Publisher()
    items = feed.series["TEST", timeframe]
    items[-1] = items[-1].model_copy(update={"data_origin": origin})
    with pytest.raises(ProducerError, match="provenance"):
        producer(feed, publisher, FixedClock(closing(feed.series["TEST", "H1"][-1]))).step()
    assert publisher.published == []


def test_a_strategy_of_another_context_is_refused() -> None:
    other = IntentContext("xm-demo-a", TradingMode.DEMO, DataOrigin.XM_DEMO)
    with pytest.raises(ProducerError, match="SIMULATED"):
        IntentProducer(
            strategy(other), source(), Publisher(), FixedClock(MONDAY), symbols=("TEST",), points=POINTS, published=()
        )


# --- une passe par barre close, aucun rattrapage --------------------------------------------------------------------


def test_the_same_closed_bar_is_decided_once() -> None:
    feed, publisher = source(), Publisher()
    clock = FixedClock(closing(feed.series["TEST", "H1"][-1]))
    made = producer(feed, publisher, clock)
    assert len(made.step()) == 1
    asked = len(feed.asked)
    clock.advance(600)
    assert made.step() == ()
    assert len(publisher.published) == 1 and len(feed.asked) == asked


def test_missed_bars_are_never_replayed() -> None:
    """La cassure date de trois barres : seule la dernière barre close est décidée, et elle ne casse rien."""
    flat = ("100.50", "100.55", "100.45", "100.50")
    feed, publisher = (
        source([b.model_copy(update={"spread_points": 3}) for b in hours(UP, flat, flat, flat)]),
        Publisher(),
    )
    last = closing(feed.series["TEST", "H1"][-1])
    assert producer(feed, publisher, FixedClock(last + timedelta(minutes=7))).step() == ()
    assert set(feed.asked) == {last} and publisher.published == []


def test_an_intent_expired_before_its_publication_is_dropped() -> None:
    @dataclass
    class Slow:
        moments: list[datetime]

        def now(self) -> datetime:
            return self.moments.pop(0) if len(self.moments) > 1 else self.moments[0]

    feed, publisher = source(), Publisher()
    close = closing(feed.series["TEST", "H1"][-1])
    late = IntentProducer(
        strategy(), feed, publisher, Slow([close, close + H1]), symbols=("TEST",), points=POINTS, published=()
    )
    assert late.step() == () and publisher.published == []


def test_a_bar_not_yet_closed_is_refused() -> None:
    """Aucune information future, même d'une source fautive."""
    feed, publisher = source(), Publisher()
    feed.leak = True
    with pytest.raises(ProducerError, match="non close"):
        producer(feed, publisher, FixedClock(closing(feed.series["TEST", "H1"][-2]))).step()
    assert publisher.published == []


def test_a_missing_last_bar_gives_no_intent() -> None:
    feed, publisher = source(), Publisher()
    late = closing(feed.series["TEST", "H1"][-1]) + H1
    assert producer(feed, publisher, FixedClock(late)).step() == () and publisher.published == []


# --- échec de publication -------------------------------------------------------------------------------------------


def test_a_failed_publication_is_raised_and_the_same_intent_comes_back() -> None:
    """Aucune erreur avalée. La même barre se décide de nouveau tant qu'elle est la dernière close, sous le même
    identifiant : la file reconnaît le doublon."""
    feed, publisher = source(), Publisher(failures=1)
    clock = FixedClock(closing(feed.series["TEST", "H1"][-1]))
    made = producer(feed, publisher, clock)
    with pytest.raises(ConnectionError):
        made.step()
    clock.advance(30)
    assert [i.intent_id for i in made.step()] == [i.intent_id for i in publisher.published]
    assert len(publisher.published) == 1


# --- livre prudent --------------------------------------------------------------------------------------------------


def earlier(now: datetime, *, symbol: str = "TEST", life: timedelta = timedelta(minutes=5)) -> TradeIntent:
    feed, publisher = source(), Publisher()
    (made,) = producer(feed, publisher, FixedClock(closing(feed.series["TEST", "H1"][-1]))).step()
    return made.model_copy(update={"symbol": symbol, "created_at": now - H1, "expires_at": now + life})


def test_a_published_intent_still_alive_counts_as_an_exposure() -> None:
    feed, publisher = source(), Publisher()
    now = closing(feed.series["TEST", "H1"][-1])
    assert producer(feed, publisher, FixedClock(now), published=[earlier(now)]).step() == ()


@pytest.mark.parametrize("change", ["expired", "other symbol"])
def test_an_expired_intent_or_another_symbol_does_not(change: str) -> None:
    feed, publisher = source(), Publisher()
    now = closing(feed.series["TEST", "H1"][-1])
    old = earlier(now, life=timedelta(0)) if change == "expired" else earlier(now, symbol="OTHER")
    assert len(producer(feed, publisher, FixedClock(now), published=[old]).step()) == 1


def test_the_published_intents_are_never_assumed_empty() -> None:
    """Un livre inconnu n'est pas un livre vide : l'appelant le donne toujours."""
    ports: tuple[Any, ...] = (strategy(), source(), Publisher(), FixedClock(MONDAY))
    options: dict[str, Any] = {"symbols": ("TEST",), "points": POINTS}
    with pytest.raises(TypeError, match="published"):
        IntentProducer(*ports, **options)


# --- configuration --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("points", [{}, {"TEST": D(0)}, {"TEST": D("-0.01")}])
def test_a_symbol_without_a_positive_point_is_refused(points: dict[str, Decimal]) -> None:
    with pytest.raises(ProducerError, match="TEST"):
        producer(source(), Publisher(), FixedClock(MONDAY), points=points)


def test_no_symbol_is_refused() -> None:
    with pytest.raises(ProducerError, match="symbole"):
        IntentProducer(strategy(), source(), Publisher(), FixedClock(MONDAY), symbols=(), points=POINTS, published=())


def test_the_clock_and_the_bars_are_in_utc() -> None:
    assert MONDAY.tzinfo is UTC
    assert bar(MONDAY, "1", "1", "1", "1").open_time_utc == MONDAY
