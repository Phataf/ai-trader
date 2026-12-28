"""À la seconde près : « la liste des ordres n'est pas complète », et « les sorties ne se décident plus »."""

from __future__ import annotations

from collections.abc import MutableMapping
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW
from traderia.control_service.exit_alerts import ExitAlerts
from traderia.control_service.orders_watch import OrdersWatch
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit

A = "xm-demo-a"
UNKNOWN, UNREAD, AGAIN = "xm_reading.orders_unknown", "xm_reading.orders_unread", "xm_reading.orders_read_again"
NOT_DECIDED, DECIDED = "xm_exits.not_decided", "xm_exits.decided_again"


class Time:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def names(logs: list[MutableMapping[str, Any]]) -> list[str]:
    return [log["event"] for log in logs]


@pytest.fixture
def time() -> Time:
    return Time()


@pytest.fixture
def watch(time: Time) -> OrdersWatch:
    return OrdersWatch(A, monotonic=time)


def absent(watch: OrdersWatch) -> None:
    watch.missing("BrokerError", unknown={}, by_hand=())


def by_hand(watch: OrdersWatch, *tickets: int, passing: int | None = None) -> None:
    unknown = dict.fromkeys(tickets, "STOP_LIMIT")
    if passing is not None:
        unknown[passing] = "CHANGING"
    watch.missing("UnknownOrdersError", unknown=unknown, by_hand=tickets)


def test_a_missing_list_is_said_at_sixty_seconds_then_every_five_minutes(watch: OrdersWatch, time: Time) -> None:
    said: list[tuple[int, str]] = []
    for elapsed in (0, 59, 60, 61, 359, 360, 361):
        time.now = 1000.0 + elapsed
        with capture_logs() as logs:
            absent(watch)
        said += [(elapsed, name) for name in names(logs)]
    assert said == [(60, UNREAD), (360, UNREAD)]


def test_only_a_whole_list_starts_the_minute_again(watch: OrdersWatch, time: Time) -> None:
    absent(watch)
    time.now += 59
    with capture_logs() as logs:
        watch.whole()
        absent(watch)
        time.now += 59
        absent(watch)
    assert logs == []  # rien n'avait été dit : rien ne finit
    time.now += 1
    with capture_logs() as logs:
        absent(watch)
    assert names(logs) == [UNREAD]


def test_the_line_names_every_unknown_order_with_its_own_cause(watch: OrdersWatch) -> None:
    with capture_logs() as logs:
        watch.missing("UnknownOrdersError", unknown={30: "OTHER", 21: "CHANGING"}, by_hand=[30])
    assert logs == [
        {
            "event": UNKNOWN,
            "log_level": "critical",
            "account_ref": A,
            "order_tickets": [21, 30],
            "why": ["CHANGING", "OTHER"],
            "waited_seconds": 0,
            "error_type": "UnknownOrdersError",
        }
    ]


def test_another_order_to_withdraw_is_said_at_once_and_a_passing_one_changes_nothing(
    watch: OrdersWatch, time: Time
) -> None:
    said: list[tuple[int, str]] = []
    for elapsed, tickets, passing in ((0, (21,), None), (2, (21,), 40), (4, (21,), None), (6, (21, 22), None)):
        time.now = 1000.0 + elapsed
        with capture_logs() as logs:
            by_hand(watch, *tickets, passing=passing)
        said += [(elapsed, name) for name in names(logs)]
    assert said == [(0, UNKNOWN), (6, UNKNOWN)]


def test_an_order_to_withdraw_does_not_hide_a_list_that_then_fails(watch: OrdersWatch, time: Time) -> None:
    """Le même manque continue : la minute compte depuis son début."""
    with capture_logs() as logs:
        by_hand(watch, 21)
        time.now += 60
        absent(watch)
        watch.whole()
        watch.whole()
    assert names(logs) == [UNKNOWN, UNREAD, AGAIN]


# --- les sorties ne se décident plus ----------------------------------------------------------------------------------


@pytest.fixture
def exits(time: Time) -> ExitAlerts:
    return ExitAlerts(A, unconfirmed=tuple, clock=FixedClock(NOW), monotonic=time)


def test_never_decided_counts_from_the_start(exits: ExitAlerts, time: Time) -> None:
    said: list[tuple[int, str]] = []
    for elapsed in (0, 59, 60, 61, 359, 360):
        time.now = 1000.0 + elapsed
        with capture_logs() as logs:
            exits.say_undecided(quiet=False)
        said += [(elapsed, name) for name in names(logs)]
    assert said == [(60, NOT_DECIDED), (360, NOT_DECIDED)]


def test_a_decision_starts_the_minute_again_and_ends_the_alert_once(exits: ExitAlerts, time: Time) -> None:
    time.now += 59
    exits.decided()
    time.now += 59
    with capture_logs() as logs:
        exits.say_undecided(quiet=False)
        time.now += 1
        exits.say_undecided(quiet=False)
        exits.decided()
        exits.say_undecided(quiet=False)
        exits.say_undecided(quiet=False)
    assert names(logs) == [NOT_DECIDED, DECIDED]
    assert (logs[0]["log_level"], logs[0]["waited_seconds"], logs[0]["account_ref"]) == ("critical", 60, A)
    assert logs[1]["log_level"] == "info"
