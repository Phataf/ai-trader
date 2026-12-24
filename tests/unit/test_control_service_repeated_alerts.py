"""Dire tout de suite, redire toutes les cinq minutes, dire la fin (``control_service.repeated_alerts``)."""

from __future__ import annotations

import pytest

from traderia.control_service.repeated_alerts import REPEAT, RepeatedAlerts

pytestmark = pytest.mark.unit


class Bench:
    def __init__(self) -> None:
        self.now = 0.0
        self.alerts = RepeatedAlerts(lambda: self.now)


def test_it_is_said_at_once_then_every_five_minutes() -> None:
    bench = Bench()
    said = []
    for _ in range(int(3 * REPEAT.total_seconds()) + 1):
        if bench.alerts.due("un"):
            said.append(bench.now)
        bench.now += 1
    assert said == [0, 300, 600, 900]


def test_a_change_is_said_at_once() -> None:
    bench = Bench()
    said = [bench.alerts.due("un", about) for about in ([1], [1], [1, 2], [1, 2], [2])]
    assert said == [True, False, True, False, True]


def test_each_event_has_its_own_delay() -> None:
    bench = Bench()
    assert bench.alerts.due("un") and bench.alerts.due("deux") and not bench.alerts.due("un")


def test_the_end_is_true_once_and_what_comes_back_is_said_at_once() -> None:
    bench = Bench()
    assert not bench.alerts.over("un")
    bench.alerts.due("un")
    assert bench.alerts.over("un") and not bench.alerts.over("un")
    assert bench.alerts.due("un")
