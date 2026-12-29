"""« Fermé à coup sûr » (``control_service.market_closed``) : un essai par doute. Au moindre doute, la réponse est non.

Les jours sont ceux de mars 2027 : le 5 est un vendredi, le 7 un dimanche, le 10 un mercredi, le 13 un samedi.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest

from traderia.config.market_sessions import DeclaredSessions
from traderia.control_service.market_closed import QUIET_SECONDS, REREAD_SECONDS, SEEN_WITHIN_SECONDS, ClosedForSure
from traderia.core.contracts.enums import Weekday
from traderia.core.contracts.market import TradingSession
from traderia.core.ports import ClockRegressionError, FixedClock

pytestmark = pytest.mark.unit

SYMBOL = "EURUSD#"
OTHER = "GBPUSD#"
UTC_PLUS_2, UTC_PLUS_3 = 7200, 10800
WORKDAYS = (Weekday.MONDAY, Weekday.TUESDAY, Weekday.WEDNESDAY, Weekday.THURSDAY, Weekday.FRIDAY)
SESSIONS = tuple(TradingSession(day=day, start_minute=5, end_minute=23 * 60 + 55) for day in WORKDAYS)
SATURDAY = datetime(2027, 3, 13, 12, 0, tzinfo=UTC)


def declared(sessions: tuple[TradingSession, ...] = SESSIONS) -> DeclaredSessions:
    return DeclaredSessions(
        observed_on=date(2027, 3, 1), valid_until=date(2027, 4, 30), evidence="essai", sessions=sessions
    )


def at(day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(2027, 3, day, hour, minute, tzinfo=UTC)


class Bench:
    def __init__(
        self,
        now: datetime = SATURDAY,
        *,
        offsets: tuple[int, ...] = (UTC_PLUS_2,),
        sessions: tuple[TradingSession, ...] = SESSIONS,
    ) -> None:
        self.clock = FixedClock(now)
        self.seconds = 0.0
        self.offsets = offsets
        self.rule = ClosedForSure(
            {SYMBOL: declared(sessions)},
            possible_offsets=lambda: self.offsets,
            clock=self.clock,
            monotonic=lambda: self.seconds,
        )

    def price(self, time_msc: int = 1, *, after: float = 0.0) -> None:
        self.seconds += after
        self.rule.seen(SYMBOL, time_msc)

    def quiet_price(self) -> None:
        """Deux lectures du même prix, assez éloignées."""
        self.price()
        self.price(after=QUIET_SECONDS)

    @property
    def closed(self) -> bool:
        return self.rule.closed(SYMBOL)


def test_a_quiet_weekend_with_a_current_list_is_closed_for_sure() -> None:
    bench = Bench()
    bench.quiet_price()
    assert bench.closed
    assert bench.rule.all_closed([SYMBOL])


def test_an_unlisted_symbol_is_never_closed() -> None:
    bench = Bench()
    bench.quiet_price()
    bench.rule.seen(OTHER, 1)
    bench.seconds += QUIET_SECONDS
    bench.rule.seen(OTHER, 1)
    assert not bench.rule.closed(OTHER)
    assert not bench.rule.all_closed([SYMBOL, OTHER])


def test_no_symbol_at_all_is_not_every_market_closed() -> None:
    assert not Bench().rule.all_closed([])


def test_a_list_without_any_session_proves_nothing() -> None:
    bench = Bench(sessions=())
    bench.quiet_price()
    assert not bench.closed


def test_a_price_never_read_proves_nothing() -> None:
    assert not Bench().closed


def test_a_price_read_once_is_not_yet_quiet() -> None:
    bench = Bench()
    bench.price()
    bench.seconds += QUIET_SECONDS
    assert not bench.closed


def test_two_reads_close_together_are_not_a_quiet_price() -> None:
    bench = Bench()
    bench.price()
    bench.price(after=10)
    bench.seconds += QUIET_SECONDS - 9
    assert not bench.closed


def test_a_new_price_proves_the_market_open_whatever_the_list_says() -> None:
    bench = Bench()
    bench.quiet_price()
    bench.price(2, after=1)
    assert not bench.closed
    bench.price(2, after=QUIET_SECONDS)
    assert bench.closed


def test_a_price_no_longer_read_proves_nothing() -> None:
    bench = Bench()
    bench.quiet_price()
    bench.seconds += SEEN_WITHIN_SECONDS + 1
    assert not bench.closed


@pytest.mark.parametrize("day", [date(2027, 2, 27), date(2027, 5, 1)], ids=["before", "after"])
def test_outside_the_dates_of_the_list_nothing_is_sure(day: date) -> None:
    bench = Bench(datetime(day.year, day.month, day.day, 12, 0, tzinfo=UTC))
    bench.quiet_price()
    assert not bench.closed


def test_without_any_server_offset_nothing_is_sure() -> None:
    bench = Bench(offsets=())
    bench.quiet_price()
    assert not bench.closed


def test_an_unlisted_holiday_is_not_closed_even_with_a_quiet_price() -> None:
    bench = Bench(at(10, 12))
    bench.quiet_price()
    assert not bench.closed


@pytest.mark.parametrize(
    ("now", "expected"),
    [(at(5, 22, 54), False), (at(5, 22, 55), True), (at(7, 21, 4), True), (at(7, 21, 5), False)],
    ids=["friday-too-early", "friday", "sunday", "sunday-too-late"],
)
def test_an_hour_of_margin_on_each_side_of_the_weekend(now: datetime, expected: bool) -> None:
    bench = Bench(now)  # serveur à UTC+2 : la plage jugée va de maintenant + 1 h à maintenant + 3 h
    bench.quiet_price()
    assert bench.closed is expected


def test_every_possible_offset_must_find_the_market_closed() -> None:
    bench = Bench(at(7, 21, 4) - timedelta(hours=1), offsets=(UTC_PLUS_2, UTC_PLUS_3))
    bench.quiet_price()
    assert bench.closed
    bench.clock.advance(60)
    assert not bench.closed


def test_an_awaited_price_is_asked_at_most_once_a_minute() -> None:
    bench = Bench()
    assert bench.rule.read_due(SYMBOL)
    bench.seconds += REREAD_SECONDS - 1
    assert not bench.rule.read_due(SYMBOL)  # même sans réponse à la première demande
    bench.seconds += 1
    assert bench.rule.read_due(SYMBOL)
    assert bench.rule.read_due(OTHER)


def test_a_price_just_read_by_another_is_not_asked_again() -> None:
    bench = Bench()
    bench.price()
    bench.seconds += REREAD_SECONDS - 1
    assert not bench.rule.read_due(SYMBOL)
    bench.seconds += 1
    assert bench.rule.read_due(SYMBOL)


def test_one_read_a_minute_is_enough_to_stay_sure() -> None:
    bench = Bench()
    bench.price()
    for _ in range(10):
        bench.price(after=REREAD_SECONDS + 10)  # une minute et un passage
    bench.seconds += REREAD_SECONDS + 10
    assert bench.closed


class _ClockGoneBack:
    def now(self) -> datetime:
        raise ClockRegressionError("essai")


def test_a_clock_that_went_back_answers_no_without_raising() -> None:
    seconds = [0.0]
    rule = ClosedForSure(
        {SYMBOL: declared()},
        possible_offsets=lambda: (UTC_PLUS_2,),
        clock=_ClockGoneBack(),
        monotonic=lambda: seconds[0],
    )
    rule.seen(SYMBOL, 1)
    seconds[0] = QUIET_SECONDS
    rule.seen(SYMBOL, 1)
    assert not rule.closed(SYMBOL)
