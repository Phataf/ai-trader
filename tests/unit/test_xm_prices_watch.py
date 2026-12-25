"""Quand ne plus demander un prix, et quand dire qu'il manque (``control_service.xm_prices_watch``, ADR 0058, § 8).

Ici, les règles seules, sans terminal ni quota. Leur branchement se prouve dans ``test_xm_prices.py``. Les durées sont
écrites dans l'essai, jamais lues dans le module : un nombre changé là-bas doit rougir ici."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import Any

import pytest
from structlog.testing import capture_logs

from traderia.control_service.xm_prices_watch import MissingPrices, PricePausedError, PricePauses, require_usable
from traderia.core.ports import BrokerSymbolError, BrokerTick

pytestmark = pytest.mark.unit

ACCOUNT = "sim-s01"
EUR, GBP, JPY = "EURUSD", "GBPUSD", "USDJPY"
TEN_MINUTES = 600
AGAIN = 300
CODE = -10_005


class Bench:
    def __init__(self) -> None:
        self.now = 1000.0
        self.closed: set[str] = set()
        self.pauses = PricePauses(account_ref=ACCOUNT, monotonic=lambda: self.now)
        self.missing = MissingPrices(
            account_ref=ACCOUNT, market_closed=lambda symbol: symbol in self.closed, monotonic=lambda: self.now
        )


@pytest.fixture
def bench() -> Bench:
    return Bench()


def said(act: Callable[[], object]) -> list[dict[str, Any]]:
    with capture_logs() as logs:
        act()
    return [dict(log) for log in logs]


def line(event: str, level: str, symbol: str = EUR, **more: Any) -> dict[str, Any]:
    return {"event": event, "log_level": level, "account_ref": ACCOUNT, "symbol": symbol, **more}


# --- la pause ---------------------------------------------------------------------------------------------------------


def test_a_pause_is_told_with_the_code_then_ends_once_at_ten_minutes(bench: Bench) -> None:
    assert said(lambda: bench.pauses.begin(EUR, CODE)) == [
        line("price_pause.started", "warning", all_symbols=False, pause_seconds=TEN_MINUTES, code=CODE)
    ]
    bench.now += TEN_MINUTES - 1
    assert said(lambda: bench.pauses.paused(EUR)) == [] and bench.pauses.paused(EUR)
    bench.now += 1
    assert said(lambda: bench.pauses.paused(EUR)) == [line("price_pause.ended", "info", waited_seconds=TEN_MINUTES)]
    assert not bench.pauses.paused(EUR) and said(lambda: bench.pauses.paused(EUR)) == []


def test_one_symbol_paused_leaves_the_others(bench: Bench) -> None:
    bench.pauses.begin(EUR, CODE)
    bench.pauses.require_open(GBP)
    with pytest.raises(PricePausedError) as paused:
        bench.pauses.require_open(EUR)
    assert not paused.value.every


def test_two_symbols_paused_pause_every_price(bench: Bench) -> None:
    bench.pauses.begin(EUR, CODE)
    bench.now += 60
    (started,) = said(lambda: bench.pauses.begin(GBP, CODE))
    assert started["all_symbols"] is True
    with pytest.raises(PricePausedError) as paused:
        bench.pauses.require_open(JPY)
    assert paused.value.every
    bench.now += TEN_MINUTES - 60  # la première finit : une seule reste
    bench.pauses.require_open(JPY)
    assert bench.pauses.paused(GBP)


def test_a_pause_counts_from_its_last_failure(bench: Bench) -> None:
    bench.pauses.begin(EUR, CODE)
    bench.now += 500
    bench.pauses.begin(EUR, CODE)
    bench.now += 500
    assert bench.pauses.paused(EUR)


# --- un prix impossible -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("hour", "bid", "ask"),
    [
        (0, "1.1", "1.2"),
        (-1, "1.1", "1.2"),
        (1, "0", "1.2"),
        (1, "-1", "1.2"),
        (1, "1.2", "1.1"),
        (1, "NaN", "1.1"),
        (1, "1.1", "NaN"),
        (1, "1.1", "Infinity"),
    ],
)
def test_an_impossible_price_is_no_price(hour: int, bid: str, ask: str) -> None:
    with pytest.raises(BrokerSymbolError):
        require_usable(BrokerTick(time_msc=hour, bid=Decimal(bid), ask=Decimal(ask)))


@pytest.mark.parametrize("ask", ["1.1", "1.10001"])
def test_a_price_without_a_spread_is_still_a_price(ask: str) -> None:
    require_usable(BrokerTick(time_msc=1, bid=Decimal("1.1"), ask=Decimal(ask)))


# --- un prix qui manque -----------------------------------------------------------------------------------------------


def misses(bench: Bench, seconds: int, *, every: int = 60) -> list[tuple[int, dict[str, Any]]]:
    """Le même prix manque à chaque demande ; chaque ligne avec sa seconde, comptée depuis la première demande."""
    start = bench.now
    told: list[tuple[int, dict[str, Any]]] = []
    while bench.now - start <= seconds:
        told += [(int(bench.now - start), one) for one in said(lambda: bench.missing.missed(EUR))]
        bench.now += every
    return told


def lasting(waited: int) -> dict[str, Any]:
    return line("xm_prices.lasting", "critical", waited_seconds=waited)


def test_a_missing_price_is_told_at_ten_minutes_then_every_five_until_it_is_read(bench: Bench) -> None:
    assert misses(bench, 1000) == [(600, lasting(600)), (900, lasting(900))]
    assert said(lambda: bench.missing.read(EUR)) == [line("xm_prices.back", "warning")]
    assert said(lambda: bench.missing.read(EUR)) == []
    assert misses(bench, TEN_MINUTES - 60) == []  # le compte repart


def test_a_price_read_before_ten_minutes_has_no_end_to_tell(bench: Bench) -> None:
    assert misses(bench, TEN_MINUTES - 60) == []
    assert said(lambda: bench.missing.read(EUR)) == []


def test_no_price_at_all_is_told_at_once(bench: Bench) -> None:
    assert said(lambda: bench.missing.missed(EUR, every_paused=True)) == [lasting(0)]
    bench.now += AGAIN - 1
    assert said(lambda: bench.missing.missed(EUR, every_paused=True)) == []


def test_a_closed_market_starts_the_count_again(bench: Bench) -> None:
    assert misses(bench, 540) == []
    bench.closed.add(EUR)
    assert said(lambda: bench.missing.missed(EUR, every_paused=True)) == []
    bench.closed.clear()
    assert misses(bench, 540) == []


def test_two_failures_far_apart_are_not_a_duration(bench: Bench) -> None:
    bench.missing.missed(EUR)
    bench.now += TEN_MINUTES
    assert said(lambda: bench.missing.missed(EUR)) == []


def test_two_symbols_never_share_a_count(bench: Bench) -> None:
    bench.missing.missed(EUR)
    bench.now += 599
    bench.missing.missed(EUR)
    bench.now += 1
    assert said(lambda: bench.missing.missed(GBP)) == []
    assert said(lambda: bench.missing.missed(EUR)) == [lasting(600)]


def test_a_price_the_contract_refuses_is_told_once_and_counts_as_missing(bench: Bench) -> None:
    unusable = line("xm_prices.unusable", "warning")
    assert said(lambda: bench.missing.refused_by_the_contract(EUR)) == [unusable]
    bench.now += 1
    assert said(lambda: bench.missing.refused_by_the_contract(EUR)) == []
    bench.missing.read(EUR)
    assert said(lambda: bench.missing.refused_by_the_contract(EUR)) == [unusable]
    bench.now += 599
    bench.missing.missed(EUR)
    bench.now += 1
    assert said(lambda: bench.missing.missed(EUR)) == [lasting(600)]
