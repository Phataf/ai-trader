"""Les deux lignes d'une fermeture abîmée (``control_service.damaged_closes``) : quand elles s'écrivent, et leur fin."""

from __future__ import annotations

from collections.abc import MutableMapping
from typing import Any
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from traderia.control_service.damaged_closes import FREE, HELD, DamagedCloses
from traderia.core.ids import uuid7

pytestmark = pytest.mark.unit

DAMAGED = "management_command_record_damaged"
NONE = frozenset[int]()


class Desk:
    def __init__(self) -> None:
        self.now = 0.0
        self.damaged: frozenset[UUID] = frozenset()
        self.alerts = DamagedCloses("xm-demo-a", damaged=lambda: self.damaged, monotonic=lambda: self.now)

    def reads(self, *tickets: int) -> list[MutableMapping[str, Any]]:
        with capture_logs() as logs:
            self.alerts.positions_held(frozenset(tickets))
        return logs

    def reminds(self) -> list[MutableMapping[str, Any]]:
        with capture_logs() as logs:
            self.alerts.remind()
        return logs


@pytest.fixture
def desk() -> Desk:
    return Desk()


def lines(logs: list[MutableMapping[str, Any]]) -> list[tuple[str, str, list[int]]]:
    return [(line["event"], line["log_level"], line["position_tickets"]) for line in logs]


def held(*tickets: int) -> tuple[str, str, list[int]]:
    return (HELD, "critical", list(tickets))


def free(*tickets: int) -> tuple[str, str, list[int]]:
    return (FREE, "info", list(tickets))


def test_a_position_held_is_told_at_once_then_every_five_minutes(desk: Desk) -> None:
    assert lines(desk.reads(501)) == [held(501)]
    told = 0
    for _ in range(300):  # dix minutes, un passage toutes les deux secondes
        desk.now += 2
        told += len(desk.reads(501)) + len(desk.reminds())
    assert told == 2


def test_the_reminder_does_not_need_any_reading(desk: Desk) -> None:
    """Base ou terminal perdus : rien ne se lit, et la position reste retenue."""
    desk.reads(501)
    desk.now += 300
    assert lines(desk.reminds()) == [held(501)] and desk.reminds() == []


def test_the_first_reading_that_finds_none_writes_the_end(desk: Desk) -> None:
    """L'alerte du programme précédent est peut-être encore ouverte."""
    assert lines(desk.reads()) == [free()]
    assert desk.reads() == [] and desk.reminds() == []


def test_before_any_reading_nothing_is_said(desk: Desk) -> None:
    assert desk.reminds() == []


def test_the_end_is_written_once_and_a_second_alert_is_told_at_once(desk: Desk) -> None:
    desk.reads(501)
    assert lines(desk.reads()) == [free()]
    assert desk.reads() == []
    desk.now += 10
    assert lines(desk.reads(501)) == [held(501)]


def test_a_position_freed_does_not_end_the_alert_of_the_others(desk: Desk) -> None:
    desk.reads(501, 502)
    assert lines(desk.reads(502)) == [free(501), held(502)]


def test_one_more_position_is_told_at_once(desk: Desk) -> None:
    desk.reads(501)
    assert lines(desk.reads(501, 502)) == [held(501, 502)]


def test_the_two_alerts_do_not_wait_for_each_other(desk: Desk) -> None:
    """La ligne abîmée se rappelle aussi, avec son propre rythme et sans dire de position."""
    desk.damaged = frozenset({uuid7()})
    desk.reminds()
    desk.reads(501)
    desk.now += 300
    assert [line["event"] for line in desk.reminds()] == [DAMAGED, HELD]
    desk.reads()
    desk.now += 300
    assert [line["event"] for line in desk.reminds()] == [DAMAGED]
