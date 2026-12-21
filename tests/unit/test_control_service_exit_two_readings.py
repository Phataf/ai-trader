"""The rebuilt exit book ends an exit only on two readings without its position (1.7.3, correction of S2).

``next_step`` may advise ``DONE`` on a single empty reading: that advice sends nothing and writes nothing. Only
``ExitBook.done(gone=proof)`` ends an exit, and the recovery calls it only with a proof made of two distinct readings,
at least 10 s apart on both clocks. A misleading empty list therefore delays an exit by one pass, and never ends it.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID, uuid4

import pytest

from tests.factories import NOW
from traderia.control.absence import PositionsSnapshot
from traderia.control.exit_book import ExitDone, ExitOpened, MemoryExitDutyStore
from traderia.control.exits import CommandReading, ExitStep, PositionsReading, next_step
from traderia.control_service.exit_recovery import ExitRecovery, RecoveryPhase
from traderia.core.contracts.enums import ManagementReason
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit

A = "xm-demo-a"


def snap(
    *present: int, wall: float = 1, mono: float | None = None, reading_id: UUID | None = None
) -> PositionsSnapshot:
    return PositionsSnapshot(
        account_ref=A,
        reading_id=reading_id or uuid4(),
        at=NOW + timedelta(seconds=wall),
        monotonic=500 + (wall if mono is None else mono),
        tickets=frozenset(present),
    )


def rebuilt(*tickets: int) -> tuple[ExitRecovery, MemoryExitDutyStore, FixedClock]:
    store = MemoryExitDutyStore()
    for ticket in tickets:
        store.append(ExitOpened(account_ref=A, position_ticket=ticket, reason=ManagementReason.MISSING_STOP, at=NOW))
    clock = FixedClock(NOW + timedelta(seconds=30))
    rec = ExitRecovery(store, clock, accounts=frozenset({A}))
    assert rec.rebuild()
    return rec, store, clock


def open_tickets(rec: ExitRecovery) -> list[int]:
    assert rec.book is not None
    return [d.position_ticket for d in rec.book.open_duties(A)]


def test_one_reading_without_the_position_keeps_the_exit_due_and_opens_the_account() -> None:
    rec, store, _ = rebuilt(7)
    assert rec.positions_read(A, snap()) is True
    assert rec.phase(A) is RecoveryPhase.OPEN
    assert open_tickets(rec) == [7]
    assert not any(isinstance(e, ExitDone) for e in store.events())
    due = rec.exits_due(A, as_of=NOW + timedelta(seconds=30))
    assert due is not None and due.position_tickets == (7,)


@pytest.mark.parametrize(
    ("wall", "mono"),
    [(5, 5), (10, 9.5), (9.5, 10)],
    ids=["five-seconds", "monotonic-short", "wall-short"],
)
def test_two_readings_closer_than_ten_seconds_keep_the_exit_due(wall: float, mono: float) -> None:
    rec, store, _ = rebuilt(7)
    rec.positions_read(A, snap(wall=1))
    rec.positions_read(A, snap(wall=1 + wall, mono=1 + mono))
    assert open_tickets(rec) == [7]
    assert not any(isinstance(e, ExitDone) for e in store.events())


def test_the_same_snapshot_twice_keeps_the_exit_due() -> None:
    rec, _, _ = rebuilt(7)
    first = snap()
    rec.positions_read(A, first)
    rec.positions_read(A, first)
    assert open_tickets(rec) == [7]


def test_two_distinct_readings_ten_seconds_apart_end_the_exit_with_both_identifiers() -> None:
    rec, store, clock = rebuilt(7, 8)
    first, second = snap(8, wall=1), snap(8, wall=11)
    rec.positions_read(A, first)
    rec.positions_read(A, second)
    assert open_tickets(rec) == [8]
    assert store.events()[-1] == ExitDone(
        account_ref=A,
        position_ticket=7,
        positions_read_at=second.at,
        first_reading_id=first.reading_id,
        second_reading_id=second.reading_id,
        at=clock.now(),
    )
    due = rec.exits_due(A, as_of=second.at + timedelta(seconds=1))
    assert due is not None and due.position_tickets == (8,)


def test_a_position_seen_again_between_the_two_readings_keeps_the_exit_due() -> None:
    rec, _, _ = rebuilt(7)
    rec.positions_read(A, snap(wall=1))
    rec.positions_read(A, snap(7, wall=6))
    rec.positions_read(A, snap(wall=12))
    assert open_tickets(rec) == [7]
    rec.positions_read(A, snap(wall=22))
    assert open_tickets(rec) == []


def test_a_single_empty_reading_advised_done_never_ends_the_exit() -> None:
    """``next_step`` says DONE on one empty reading; the book still holds the exit and the next pass reads again."""
    rec, store, clock = rebuilt(7)
    assert rec.book is not None
    (duty,) = rec.book.open_duties(A)
    empty = snap()
    journal: dict[UUID, CommandReading] = {}  # aucune commande émise
    reading = PositionsReading(at=empty.at, tickets=empty.tickets)
    advice = next_step(duty, positions=reading, read=journal.get, now=clock.now())
    assert advice.step is ExitStep.DONE
    rec.positions_read(A, empty)
    assert open_tickets(rec) == [7]
    assert not any(isinstance(e, ExitDone) for e in store.events())
