"""Les lecteurs du courtier et l'heure du serveur : ce qui n'est pas daté n'est pas rendu.

Le faux courtier est ici en avance sur l'UTC, comme un serveur réel ; l'écart est mesuré, jamais supposé. Tant qu'une
seule mesure existe, ni prix, ni compte. Une fenêtre de collecte qui traverse un changement d'écart est refusée avant
toute lecture : convertie borne par borne, elle peut finir avant de commencer et revenir vide, sans erreur.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

import pytest

from tests.fake_broker_support import FX, GOLD, OFFSET_SECONDS, START, fx_symbol, gold_symbol, make_broker
from tests.mt5_support import ACCOUNT_REF
from tests.unit.test_mt5_clock_periods import measured, raw, server_clock
from traderia.core.contracts import Side, TradingMode
from traderia.core.ports import BrokerClockError, FixedClock
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.feed import ConnectorFeed
from traderia.mt5.service import AttestedRows
from traderia.mt5.timestamps import TimestampNormalizer
from traderia.runtime.broker import BrokerFactsReader

pytestmark = pytest.mark.unit

NOTHING: dict[str, UUID] = {}
MINUTE = timedelta(minutes=1)


def priced() -> tuple[FakeBroker, FixedClock]:
    clock = FixedClock(START)
    broker = make_broker(clock, symbols=(fx_symbol(), gold_symbol()))
    broker.push_tick(FX, Decimal("1.08000"), Decimal("1.08010"))
    broker.push_tick(GOLD, Decimal("2000.00"), Decimal("2000.20"))
    return broker, clock


def reader(broker: FakeBroker, clock: FixedClock, normalizer: TimestampNormalizer) -> BrokerFactsReader:
    return BrokerFactsReader(
        account_ref=ACCOUNT_REF,
        broker=broker,
        clock=clock,
        mode=TradingMode.DEMO,
        normalizer=normalizer,
        resolve_command=NOTHING.get,
        guardian_magic=None,
        server_clock=None,
        other_accounts=None,
    )


# --- R6 et R9 : les faits lus pour le jugement ------------------------------------------------------------------------


def test_a_single_measure_gives_neither_a_price_nor_an_account() -> None:
    """Sans prix ni compte, le jugement refuse déjà l'entrée ; un prix mal daté, lui, passerait la fraîcheur."""
    broker, clock = priced()
    normalizer = server_clock()
    normalizer.assess(measured(START, OFFSET_SECONDS))
    facts = reader(broker, clock, normalizer).broker_facts(ACCOUNT_REF, GOLD, frozenset())
    assert facts.symbols is not None and facts.symbols[GOLD].tick is None
    assert facts.account is None
    assert facts.resting is not None  # les ordres en attente n'ont pas d'heure à convertir


def test_two_measures_give_the_price_and_the_account_at_the_utc_time() -> None:
    broker, clock = priced()
    broker.inject_position(FX, Side.BUY, Decimal("0.01"), stop_loss=Decimal("1.07000"))
    normalizer = server_clock()
    for created in (START - 2 * MINUTE, START):
        normalizer.assess(measured(created, OFFSET_SECONDS))
    facts = reader(broker, clock, normalizer).broker_facts(ACCOUNT_REF, GOLD, frozenset())
    assert facts.symbols is not None and facts.account is not None
    tick = facts.symbols[GOLD].tick
    assert tick is not None
    assert (tick.time_utc, tick.time_msc // 1000) == (START, raw(START, OFFSET_SECONDS))
    assert facts.account.server_time == START
    assert [position.opened_at for position in facts.account.positions] == [START]


# --- R7 : la fenêtre de collecte --------------------------------------------------------------------------------------


class DirectService:
    """Exécute la lecture sur place et la note : une fenêtre refusée ne doit en demander aucune."""

    def __init__(self, broker: FakeBroker) -> None:
        self.broker = broker
        self.reads: list[str] = []

    def read_rows(
        self, priority: object, category: object, operation: str, fn: Callable[[Any], tuple[Any, ...]], **_: object
    ) -> Future[AttestedRows[Any]]:
        self.reads.append(operation)
        future: Future[AttestedRows[Any]] = Future()
        future.set_result(AttestedRows(rows=fn(self.broker), provenance=cast(Any, None), receipt=None))
        return future


def feed_of(normalizer: TimestampNormalizer, broker: FakeBroker) -> tuple[ConnectorFeed, DirectService]:
    service = DirectService(broker)
    return ConnectorFeed(cast(Any, service), broker, normalizer, TradingMode.DEMO, ACCOUNT_REF), service


def periods(*offsets: int) -> tuple[TimestampNormalizer, list[datetime]]:
    """Une période de quatre heures par écart, séparées de cinq minutes ; rend aussi le milieu de chacune."""
    normalizer, start, middles = server_clock(), START, []
    for offset in offsets:
        for minutes in range(0, 241, 10):
            normalizer.assess(measured(start + minutes * MINUTE, offset))
        middles.append(start + timedelta(hours=2))
        start += timedelta(hours=4, minutes=5)
    assert len(normalizer.history) == len(offsets)
    return normalizer, middles


READS: list[Any] = [
    pytest.param(lambda feed, start, end: feed.ticks(FX, start, end), id="ticks"),
    pytest.param(lambda feed, start, end: feed.bars(FX, "M1", start, end), id="bars"),
]
type Read = Callable[[ConnectorFeed, datetime, datetime], AttestedRows[Any]]


@pytest.mark.parametrize("read", READS)
@pytest.mark.parametrize(
    ("before_start", "before_end"),
    [pytest.param(20, 10, id="all-before"), pytest.param(10, -10, id="starts-before")],
)
def test_a_window_before_the_first_period_is_refused_unread(read: Read, before_start: int, before_end: int) -> None:
    normalizer, _ = periods(5400)
    feed, service = feed_of(normalizer, priced()[0])
    with pytest.raises(BrokerClockError):
        read(feed, START - before_start * MINUTE, START - before_end * MINUTE)
    assert service.reads == []


@pytest.mark.parametrize("read", READS)
@pytest.mark.parametrize(
    "offsets",
    [
        pytest.param((5400, 1800), id="lower"),
        pytest.param((5400, 9000), id="higher"),
        pytest.param((5400, 9000, 5400), id="there-and-back"),
    ],
)
def test_a_window_across_a_change_of_offset_is_refused_unread(read: Read, offsets: tuple[int, ...]) -> None:
    """Même si les deux bornes ont le même écart : ce qui est entre elles, à un autre écart, manquerait sans bruit."""
    normalizer, middles = periods(*offsets)
    feed, service = feed_of(normalizer, priced()[0])
    with pytest.raises(BrokerClockError):
        read(feed, middles[0], middles[-1])
    assert service.reads == []
    for middle in middles:  # la même fenêtre se relit en morceaux, chacun dans une période
        read(feed, middle - MINUTE, middle + MINUTE)
    assert len(service.reads) == len(offsets)


def test_a_window_of_one_period_gives_the_ticks_created_in_it() -> None:
    clock = FixedClock(START)
    broker = make_broker(clock)
    for _ in range(5):
        broker.push_tick(FX, Decimal("1.08000"), Decimal("1.08010"))
        clock.advance(60)
    normalizer, _ = periods(OFFSET_SECONDS)
    feed, service = feed_of(normalizer, broker)
    found = feed.ticks(FX, START + MINUTE, START + 3 * MINUTE)
    assert [tick.time_utc for tick in found.rows] == [START + MINUTE, START + 2 * MINUTE]
    assert service.reads == ["copy_ticks_range"]
