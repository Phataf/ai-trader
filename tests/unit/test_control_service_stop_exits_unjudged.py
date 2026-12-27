"""La règle du stop absent quand les entrées ne se lisent pas (``control_service.stop_exits.StopExits.unjudged``)."""

from __future__ import annotations

import pytest
from structlog.testing import capture_logs

from tests.unit.test_control_service_stop_exits import Bench
from traderia.control.unprotected import KnownEntries, StopReading

pytestmark = pytest.mark.unit

UNJUDGED = "stop_exits.unjudged"


def unread(bench: Bench) -> tuple[bool, list[str]]:
    """Un passage : les positions, sans aucune entrée ; rend la réponse, et les lignes écrites."""
    bench.now += 2
    reading = StopReading(entries=KnownEntries.of(()), positions=tuple(bench.broker.positions()), read_at=bench.now)
    with capture_logs() as logs:
        answer = bench.exits.unjudged(reading)
    return answer, [log["event"] for log in logs]


def test_nothing_can_be_missing_when_every_position_has_its_stop() -> None:
    bench = Bench()
    bench.open(stop="1.09000")
    assert unread(bench) == (True, [])
    assert bench.exits.faulty  # rien ne dit que ces stops sont ceux qui ont été confirmés


def test_a_bare_position_is_said_and_never_closed_here() -> None:
    bench = Bench()
    bench.open()
    assert unread(bench) == (False, [UNJUDGED])
    assert unread(bench) == (False, [])  # redit toutes les cinq minutes seulement
    assert bench.events() == []


def test_the_position_of_another_program_is_not_ours_to_close() -> None:
    bench = Bench()
    bench.open(magic=0)
    assert unread(bench) == (True, [])


def test_the_readings_without_entries_count_for_the_two_readings() -> None:
    bench = Bench()
    bench.open()
    unread(bench)
    assert bench.decide()
    assert len(bench.events()) == 1


def test_a_stop_put_back_meanwhile_starts_again_from_zero() -> None:
    bench = Bench()
    ticket = bench.open()
    unread(bench)
    bench.closed.add(ticket)  # la lecture suivante ne la voit plus sans stop
    assert bench.decide()
    bench.closed.clear()
    assert bench.decide() and bench.events() == []
