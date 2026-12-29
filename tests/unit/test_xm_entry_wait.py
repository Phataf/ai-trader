"""L'attente d'une intention XM en tête de file : quand elle finit, et ce que le journal en dit (ADR 0058, § 8)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW, intent
from traderia.control_service.xm_entry_wait import WAITS, EntryWait, Prepared
from traderia.core.contracts import TradeIntent
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit

LONGEST, LEFT = timedelta(seconds=40), timedelta(seconds=10)
READING, BUSY = Prepared.READING, Prepared.QUOTA_BUSY


class Bench:
    def __init__(self) -> None:
        self.wall, self.elapsed = FixedClock(NOW), 1000.0
        self.wait = EntryWait(
            account_ref="xm-demo-a", longest=LONGEST, left=LEFT, clock=self.wall, monotonic=lambda: self.elapsed
        )

    def passes(self, seconds: float) -> None:
        self.wall.advance(seconds)
        self.elapsed += seconds

    def looks(self, message_id: int, wanted: TradeIntent, answer: Prepared = READING) -> bool:
        self.wait.look(message_id)
        return self.wait.over(wanted, answer)


@pytest.fixture
def bench() -> Bench:
    return Bench()


def lasting(seconds: float) -> TradeIntent:
    return intent(created_at=NOW, expires_at=NOW + timedelta(seconds=seconds))


def over(logs: list[Any]) -> list[Any]:
    return [line for line in logs if line["event"] == "xm_entry_wait.over"]


def test_it_waits_until_the_longest_delay(bench: Bench) -> None:
    wanted = lasting(600)
    assert not bench.looks(1, wanted)
    bench.passes(39.5)
    assert not bench.looks(1, wanted)
    bench.passes(0.5)
    assert bench.looks(1, wanted)


def test_it_stops_when_too_little_validity_is_left(bench: Bench) -> None:
    wanted = lasting(30)
    assert not bench.looks(1, wanted)
    bench.passes(20)
    assert not bench.looks(1, wanted)  # dix secondes lui restent : juste assez
    bench.passes(0.1)
    assert bench.looks(1, wanted)


def test_each_intent_has_its_own_wait(bench: Bench) -> None:
    first, second = lasting(600), lasting(600)
    bench.looks(1, first)
    bench.passes(39)
    assert not bench.looks(2, second)
    bench.passes(39)
    assert not bench.looks(2, second)
    bench.passes(1)
    assert bench.looks(2, second)


def test_the_time_spent_with_the_entries_closed_does_not_count(bench: Bench) -> None:
    wanted = lasting(600)
    bench.wait.new_pass()
    assert not bench.looks(1, wanted)
    for _ in range(3):  # aucun regard
        bench.passes(30)
        bench.wait.new_pass()
    assert not bench.looks(1, wanted)
    bench.passes(39.5)
    bench.wait.new_pass()
    assert not bench.looks(1, wanted)
    bench.passes(0.5)
    bench.wait.new_pass()
    assert bench.looks(1, wanted)


def test_a_look_at_every_pass_keeps_the_same_wait(bench: Bench) -> None:
    wanted = lasting(600)
    ended = []
    for _ in range(5):
        bench.wait.new_pass()
        ended.append(bench.looks(1, wanted))
        bench.passes(10)
    assert ended == [False] * 4 + [True]


def test_entries_closed_again_and_again_still_leave_an_end(bench: Bench) -> None:
    """Un passage sur deux sans regard : la validité restante finit l'attente."""
    wanted = lasting(60)
    bench.wait.new_pass()
    while not bench.looks(1, wanted):
        for _ in range(2):
            bench.passes(5)
            bench.wait.new_pass()
        assert bench.elapsed <= 1060.0, "attente sans fin"
    assert bench.elapsed == 1060.0


def test_a_clock_set_back_does_not_make_the_wait_longer(bench: Bench) -> None:
    wanted = lasting(600)
    bench.looks(1, wanted)
    bench.passes(40)
    bench.wall.advance(-3600)
    assert bench.looks(1, wanted)


def test_the_journal_says_how_long_and_why(bench: Bench) -> None:
    wanted = lasting(600)
    with capture_logs() as logs:
        bench.looks(1, wanted, BUSY)
        bench.passes(20)
        bench.looks(1, wanted, READING)
        bench.passes(20.04)
        assert bench.looks(1, wanted, BUSY)
    [line] = over(logs)
    assert line["log_level"] == "warning" and line["account_ref"] == "xm-demo-a"
    assert (line["intent_id"], line["waited_seconds"]) == (str(wanted.intent_id), 40.0)
    assert (line["reason"], line["quota_busy"], line["in_a_row"]) == ("QUOTA_BUSY", 2, 1)


def test_the_same_intent_is_told_and_counted_once(bench: Bench) -> None:
    """La réclamation a pu échouer : la même intention revient en tête, et n'attend plus."""
    first, second = lasting(600), lasting(600)
    with capture_logs() as logs:
        bench.looks(1, first)
        bench.passes(40)
        assert bench.looks(1, first) and bench.looks(1, first)
        bench.looks(2, second)
        bench.passes(40)
        assert bench.looks(2, second)
    assert [line["in_a_row"] for line in over(logs)] == [1, 2]
    assert [line["quota_busy"] for line in over(logs)] == [0, 0]


def test_facts_ready_in_time_end_the_series(bench: Bench) -> None:
    with capture_logs() as logs:
        for place in (1, 2):
            bench.looks(place, lasting(600))
            bench.passes(40)
            assert bench.looks(place, lasting(600))
            bench.wait.ready()
    assert [line["in_a_row"] for line in over(logs)] == [1, 1]


@pytest.mark.parametrize(("longest", "left"), [(0, 10), (40, 0), (-1, 10)])
def test_a_wait_without_an_end_is_refused(longest: int, left: int) -> None:
    with pytest.raises(ValueError, match="positives"):
        EntryWait(
            account_ref="xm-demo-a",
            longest=timedelta(seconds=longest),
            left=timedelta(seconds=left),
            clock=FixedClock(NOW),
            monotonic=lambda: 0.0,
        )


def test_only_an_unfinished_reading_makes_an_intent_wait() -> None:
    assert set(Prepared) - WAITS == {Prepared.READY, Prepared.TOO_MANY_SYMBOLS}
