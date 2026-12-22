"""Arrêt demandé d'une session **simulée** : toute position du programme est inscrite au carnet des sorties.

Le motif est ``HOLDING_RULE``, un usage étendu de ce code ; l'événement « arrêt demandé » nomme les positions
concernées. Avant la demande, rien ne change : seules les règles du mandat décident.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from structlog.testing import capture_logs

from tests.unit.test_control_service_mandate_exits import CUTOFF, MAGIC, RULE, THURSDAY, A, Bench, position
from traderia.control_service.session_closing import SessionExits
from traderia.core.contracts.account import PositionState

pytestmark = pytest.mark.unit


def exits(bench: Bench) -> SessionExits:
    return SessionExits(bench.recovery, bench.exits(), account_ref=A, magic=MAGIC)


def decide(session: SessionExits, *positions: PositionState) -> bool:
    return session.decide(positions, server_offset_seconds=7200)


def test_before_the_request_only_the_mandate_decides() -> None:
    bench = Bench(THURSDAY)
    assert decide(exits(bench), position(1)) is True
    assert bench.due() == []


def test_after_the_request_every_position_of_the_program_is_due() -> None:
    bench = Bench(THURSDAY)
    session = exits(bench)
    session.close_everything()
    with capture_logs() as logs:
        assert decide(session, position(1), position(2)) is True
    assert bench.due() == [1, 2]
    assert bench.recovery.book is not None
    assert RULE in bench.recovery.book.reasons(A, 1)
    assert [log["position_tickets"] for log in logs if log["event"] == "session_exits.closing"] == [[1, 2]]


def test_a_position_that_appears_after_the_request_is_closed_too() -> None:
    """Une entrée partie juste avant la demande peut s'exécuter juste après."""
    bench = Bench(THURSDAY)
    session = exits(bench)
    session.close_everything()
    decide(session, position(1))
    decide(session, position(1), position(3))
    assert bench.due() == [1, 3]


def test_an_exit_is_written_once() -> None:
    bench = Bench(THURSDAY)
    session = exits(bench)
    session.close_everything()
    for _ in range(3):
        bench.clock.advance(60)
        assert decide(session, position(1)) is True
    written = len(bench.store.events())
    decide(session, position(1))
    assert len(bench.store.events()) == written


def test_an_unreadable_mandate_does_not_hold_the_closures_of_the_stop() -> None:
    bench = Bench(THURSDAY, signed=False)
    session = exits(bench)
    session.close_everything()
    assert decide(session, position(1)) is False  # l'échec du mandat reste visible
    assert bench.due() == [1]


def test_a_position_of_another_program_is_never_closed() -> None:
    bench = Bench(THURSDAY)
    session = exits(bench)
    session.close_everything()
    assert decide(session, position(1), position(2, magic=MAGIC + 1)) is False
    assert bench.due() == [1]


def test_an_exit_that_cannot_be_written_is_a_failure_then_tried_again() -> None:
    bench = Bench(THURSDAY)
    session = exits(bench)
    session.close_everything()
    bench.store.broken = True
    assert decide(session, position(1)) is False
    bench.store.broken = False
    assert decide(session, position(1)) is True
    assert bench.due() == [1]


def test_the_weekend_rule_and_the_stop_write_one_exit() -> None:
    bench = Bench(CUTOFF + timedelta(minutes=1))
    session = exits(bench)
    session.close_everything()
    assert decide(session, position(1)) is True
    assert bench.due() == [1]
