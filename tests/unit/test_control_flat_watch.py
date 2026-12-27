"""Un compte prouvé vide (``control.absence.FlatWatch``) : deux lectures vides, à dix secondes sur les deux horloges."""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

import pytest

from tests.factories import NOW
from traderia.control.absence import FlatWatch, PositionsSnapshot
from traderia.core.ids import uuid7

pytestmark = pytest.mark.unit


def read(
    *tickets: int, wall: float = 0, mono: float | None = None, reading_id: UUID | None = None
) -> PositionsSnapshot:
    return PositionsSnapshot(
        account_ref="xm-demo-a",
        reading_id=reading_id or uuid7(),
        at=NOW + timedelta(seconds=wall),
        monotonic=wall if mono is None else mono,
        tickets=frozenset(tickets),
    )


def proven(*snapshots: PositionsSnapshot) -> bool:
    watch = FlatWatch()
    for snapshot in snapshots:
        watch.look(snapshot)
    return watch.proven


def test_two_distant_empty_readings_prove_it() -> None:
    assert not proven()
    assert not proven(read())
    assert proven(read(), read(wall=10))
    assert proven(read(), read(wall=4), read(wall=10))  # une lecture trop proche ne recommence rien


@pytest.mark.parametrize(("wall", "mono"), [(9.9, 10), (10, 9.9)])
def test_both_clocks_must_have_run(wall: float, mono: float) -> None:
    assert not proven(read(), read(wall=wall, mono=mono))


def test_the_same_reading_twice_proves_nothing() -> None:
    once = read()
    assert not proven(once, read(wall=10, reading_id=once.reading_id))


def test_an_open_position_or_a_clock_that_steps_back_restarts() -> None:
    assert not proven(read(), read(7, wall=5), read(wall=10))
    assert not proven(read(), read(wall=-5), read(wall=3))
    assert not proven(read(), read(wall=10), read(7, wall=11))


def test_a_send_forgets_the_proof() -> None:
    watch = FlatWatch()
    watch.look(read())
    watch.look(read(wall=10))
    watch.forget()
    watch.look(read(wall=20))
    assert not watch.proven
