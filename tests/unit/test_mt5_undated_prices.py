"""Un prix dont l'heure est refusée vit-il encore ? (``traderia.mt5.undated_prices``)

La preuve est un repère brut qui **change** entre deux lectures, par symbole. Le changement est daté de la lecture
précédente : on ne sait pas quand il a eu lieu entre les deux, donc on prend le plus ancien.
"""

from __future__ import annotations

from collections.abc import MutableMapping
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest
from structlog.testing import capture_logs

from traderia.core.contracts import DataOrigin, TradingMode
from traderia.core.ports import BrokerDisconnectedError, BrokerTick
from traderia.mt5.timestamps import TimestampConvention, TimestampNormalizer
from traderia.mt5.undated_prices import REPEAT_SECONDS, PriceReader

pytestmark = pytest.mark.unit

ACCOUNT = "sim-s01"
MAX_AGE = 5
RAW = int(datetime(2027, 1, 4, 10, 0, tzinfo=UTC).timestamp()) * 1000


class Bench:
    """Deux symboles, une horloge monotone tenue à la main, et un normaliseur qui refuse toute heure."""

    data_origin = DataOrigin.SIMULATED

    def __init__(self) -> None:
        self.now = 100.0
        self.markers = {"EURUSD": RAW, "GBPUSD": RAW}
        self.broken = False
        self.bid, self.ask = Decimal("1.10000"), Decimal("1.10010")
        self.normalizer = TimestampNormalizer(ACCOUNT, TimestampConvention.SERVER_LOCAL)  # aucun écart connu
        self.reader = PriceReader(
            self,
            account_ref=ACCOUNT,
            mode=TradingMode.DEMO,
            normalizer=self.normalizer,
            monotonic=lambda: self.now,
            max_age_seconds=MAX_AGE,
        )

    def last_tick(self, symbol: str) -> BrokerTick:
        if self.broken:
            raise BrokerDisconnectedError("coupure")
        return BrokerTick(time_msc=self.markers[symbol], bid=self.bid, ask=self.ask)

    def ready(self, *, wait: float = 0, moved: str | None = None, by: int = 1000, symbol: str = "EURUSD") -> bool:
        self.now += wait
        if moved is not None:
            self.markers[moved] += by
        return self.reader.ready(symbol)

    def age(self, symbol: str = "EURUSD") -> float | None:
        price = self.reader.read(symbol)
        assert price.tick is None and price.undated is not None
        return price.undated.unchanged_seconds


@pytest.fixture
def bench() -> Bench:
    return Bench()


def told(logs: list[MutableMapping[str, Any]]) -> list[tuple[str, str]]:
    return [(log["event"].removeprefix("undated_price."), log["log_level"]) for log in logs]


# --- la preuve --------------------------------------------------------------------------------------------------------


def test_the_first_reading_after_a_start_proves_nothing(bench: Bench) -> None:
    assert not bench.ready()
    assert bench.age() is None


def test_a_second_reading_a_moment_later_that_moved_is_enough(bench: Bench) -> None:
    bench.ready()
    assert bench.ready(wait=1, moved="EURUSD")


def test_a_marker_that_goes_back_is_a_living_price(bench: Bench) -> None:
    """À l'automne, l'heure du serveur recule d'une heure."""
    bench.ready()
    assert bench.ready(wait=1, moved="EURUSD", by=-3_600_000)


def test_a_symbol_that_moves_proves_nothing_for_another(bench: Bench) -> None:
    bench.ready()
    bench.ready(symbol="GBPUSD")
    assert not bench.ready(wait=1, moved="GBPUSD")
    assert bench.ready(symbol="GBPUSD")


def test_the_proof_lasts_the_maximum_age_from_the_reading_before_the_change(bench: Bench) -> None:
    bench.ready()  # à 100
    assert bench.ready(wait=2, moved="EURUSD")  # à 102 : changé quelque part après 100
    assert bench.age() == 2
    assert bench.ready(wait=3)  # à 105
    assert not bench.ready(wait=0.5)
    assert bench.ready(wait=0.5, moved="EURUSD")


def test_a_change_found_after_a_long_silence_proves_nothing_yet(bench: Bench) -> None:
    bench.ready()
    assert not bench.ready(wait=MAX_AGE + 1, moved="EURUSD")  # il a pu bouger juste après la première lecture
    assert not bench.ready(wait=1)
    assert bench.ready(wait=1, moved="EURUSD")


def test_an_hour_that_converts_again_needs_no_proof(bench: Bench) -> None:
    assert not bench.ready()
    dated = TimestampNormalizer(ACCOUNT, TimestampConvention.UTC)
    reader = PriceReader(
        bench,
        account_ref=ACCOUNT,
        mode=TradingMode.DEMO,
        normalizer=dated,
        monotonic=lambda: bench.now,
        max_age_seconds=MAX_AGE,
    )
    assert reader.ready("EURUSD")
    price = reader.read("EURUSD")
    assert price.undated is None and price.tick is not None
    assert price.tick.time_utc == datetime(2027, 1, 4, 10, 0, tzinfo=UTC)


def test_the_watch_also_runs_while_the_hour_is_known(bench: Bench) -> None:
    """Le doute commence : ce qui a été vu juste avant compte déjà."""
    bench.reader._normalizer = TimestampNormalizer(ACCOUNT, TimestampConvention.UTC)
    assert bench.ready()
    assert bench.ready(wait=1, moved="EURUSD")
    bench.reader._normalizer = bench.normalizer
    assert bench.ready(wait=1)


def test_an_undated_price_carries_what_was_read(bench: Bench) -> None:
    price = bench.reader.read("EURUSD").undated
    assert price is not None
    assert (price.account_ref, price.symbol, price.bid, price.ask, price.data_origin) == (
        ACCOUNT,
        "EURUSD",
        Decimal("1.10000"),
        Decimal("1.10010"),
        DataOrigin.SIMULATED,
    )


def test_a_marker_outside_any_calendar_is_a_refused_hour_too(bench: Bench) -> None:
    bench.reader._normalizer = TimestampNormalizer(
        ACCOUNT, TimestampConvention.UTC
    )  # l'écart est connu, la valeur est absurde
    bench.markers["EURUSD"] = 2**62
    assert not bench.ready()
    assert bench.age() is None
    assert bench.ready(wait=1, moved="EURUSD")


@pytest.mark.parametrize(("bid", "ask"), [("0", "1.1"), ("-1", "1.1"), ("1.10010", "1.10000")])
def test_an_impossible_price_is_refused_like_a_dated_one(bench: Bench, bid: str, ask: str) -> None:
    bench.bid, bench.ask = Decimal(bid), Decimal(ask)
    for normalizer in (bench.normalizer, TimestampNormalizer(ACCOUNT, TimestampConvention.UTC)):
        bench.reader._normalizer = normalizer
        with pytest.raises(ValueError):
            bench.ready()


def test_a_failed_reading_is_not_hidden_and_forgets_nothing(bench: Bench) -> None:
    bench.ready()
    bench.broken = True
    with pytest.raises(BrokerDisconnectedError):
        bench.ready(wait=1)
    bench.broken = False
    assert bench.ready(wait=1, moved="EURUSD")


# --- ce qui se dit ----------------------------------------------------------------------------------------------------


def test_a_wait_is_told_at_once_then_critical_then_at_a_regular_interval(bench: Bench) -> None:
    with capture_logs() as logs:
        bench.ready()
        for _ in range(MAX_AGE + 1):
            bench.ready(wait=1)
    assert told(logs) == [("waiting", "warning"), ("still", "critical")]
    assert (logs[1]["account_ref"], logs[1]["symbol"], logs[1]["waited_seconds"]) == (ACCOUNT, "EURUSD", MAX_AGE + 1)
    with capture_logs() as logs:
        for _ in range(2 * REPEAT_SECONDS):
            bench.ready(wait=1)
    assert told(logs) == [("still", "critical")] * 2
    with capture_logs() as logs:
        assert bench.ready(wait=1, moved="EURUSD")
        assert bench.ready(wait=1, moved="EURUSD")
    assert told(logs) == [("alive", "info")]


def test_a_wait_left_long_ago_is_a_new_wait(bench: Bench) -> None:
    bench.ready()
    with capture_logs() as logs:
        bench.ready(wait=REPEAT_SECONDS + 1)
    assert told(logs) == [("waiting", "warning")]


def test_a_short_wait_says_when_it_ends(bench: Bench) -> None:
    with capture_logs() as logs:
        bench.ready()
        bench.ready(wait=1, moved="EURUSD")
    assert told(logs) == [("waiting", "warning"), ("alive", "info")]


def test_a_dated_price_says_nothing(bench: Bench) -> None:
    bench.reader._normalizer = TimestampNormalizer(ACCOUNT, TimestampConvention.UTC)
    with capture_logs() as logs:
        bench.ready()
        bench.ready(wait=1)
    assert logs == []


@pytest.mark.parametrize("bad", [0, -1])
def test_an_age_must_be_positive(bench: Bench, bad: int) -> None:
    with pytest.raises(ValueError):
        PriceReader(
            bench,
            account_ref=ACCOUNT,
            mode=TradingMode.DEMO,
            normalizer=bench.normalizer,
            monotonic=lambda: 0.0,
            max_age_seconds=bad,
        )
