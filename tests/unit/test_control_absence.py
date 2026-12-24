"""Two readings before concluding that a position is gone (1.7.3, correction of S2; proposal 1.7.3 v3).

A single complete reading without the position proves nothing: right after a connection the terminal may answer an
empty list before it is synchronised (H-XM-POSITIONS-SYNC, to check on a demo account). The absence is proven only by a
second, distinct snapshot, still without the position, taken at least 10 s after the first on the wall clock **and** on
the monotonic clock. The proof keeps both reading identifiers.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID, uuid4

import pytest

from tests.factories import NOW
from traderia.control.absence import GONE_MIN_SECONDS, AbsenceWatch, GoneProof, PositionsSnapshot

pytestmark = pytest.mark.unit

A, B = "xm-demo-a", "xm-demo-b"


def snap(
    *present: int, wall: float = 0, mono: float | None = None, reading_id: UUID | None = None
) -> PositionsSnapshot:
    return PositionsSnapshot(
        account_ref=A,
        reading_id=reading_id or uuid4(),
        at=NOW + timedelta(seconds=wall),
        monotonic=1000 + (wall if mono is None else mono),
        tickets=frozenset(present),
    )


def test_the_minimum_gap_is_ten_seconds() -> None:
    assert GONE_MIN_SECONDS == 10


def test_one_reading_without_the_position_proves_nothing() -> None:
    watch = AbsenceWatch()
    assert watch.observe(A, 7, snap()) is None


def test_the_same_snapshot_read_twice_proves_nothing() -> None:
    watch = AbsenceWatch()
    first = snap()
    assert watch.observe(A, 7, first) is None
    assert watch.observe(A, 7, first) is None
    later_copy = snap(wall=30, reading_id=first.reading_id)  # same identifier: the same reading, whatever its clocks
    assert watch.observe(A, 7, later_copy) is None


@pytest.mark.parametrize(
    ("wall", "mono"),
    [(9.999, 10), (10, 9.999), (9, 9), (10, 5)],
    ids=["wall-short", "monotonic-short", "both-short", "wall-ten-monotonic-five"],
)
def test_two_readings_closer_than_ten_seconds_on_either_clock_prove_nothing(wall: float, mono: float) -> None:
    watch = AbsenceWatch()
    assert watch.observe(A, 7, snap()) is None
    assert watch.observe(A, 7, snap(wall=wall, mono=mono)) is None


def test_two_distinct_readings_ten_seconds_apart_on_both_clocks_prove_the_absence() -> None:
    watch = AbsenceWatch()
    first, second = snap(), snap(wall=10)
    assert watch.observe(A, 7, first) is None
    proof = watch.observe(A, 7, second)
    assert proof is not None
    assert (proof.position_ticket, proof.first_reading_id, proof.second_reading_id) == (
        7,
        first.reading_id,
        second.reading_id,
    )
    assert proof.read_at == second.at


def test_a_short_second_reading_keeps_the_first_and_a_later_one_proves() -> None:
    watch = AbsenceWatch()
    first = snap()
    watch.observe(A, 7, first)
    assert watch.observe(A, 7, snap(wall=4)) is None
    proof = watch.observe(A, 7, snap(wall=11))
    assert proof is not None and proof.first_reading_id == first.reading_id


def test_a_position_seen_again_starts_the_wait_over() -> None:
    watch = AbsenceWatch()
    watch.observe(A, 7, snap())
    assert watch.observe(A, 7, snap(7, wall=5)) is None
    assert watch.observe(A, 7, snap(wall=12)) is None  # a new first reading
    assert watch.observe(A, 7, snap(wall=21)) is None
    assert watch.observe(A, 7, snap(wall=22)) is not None


@pytest.mark.parametrize(("wall", "mono"), [(-1, 20), (20, -1)], ids=["wall-back", "monotonic-back"])
def test_a_clock_that_goes_back_starts_the_wait_over(wall: float, mono: float) -> None:
    watch = AbsenceWatch()
    watch.observe(A, 7, snap())
    assert watch.observe(A, 7, snap(wall=wall, mono=mono)) is None
    later = snap(wall=wall + 10, mono=mono + 10)
    proof = watch.observe(A, 7, later)
    assert proof is not None and proof.second_reading_id == later.reading_id


def test_accounts_and_positions_are_watched_apart() -> None:
    watch = AbsenceWatch()
    watch.observe(A, 7, snap())
    assert watch.observe(B, 7, snap(wall=10)) is None  # another account: its first reading
    assert watch.observe(A, 8, snap(wall=10)) is None  # another position: its first reading
    assert watch.observe(A, 7, snap(wall=10)) is not None


def test_a_proof_cannot_be_built_by_hand_without_its_conditions() -> None:
    first = snap()
    for second in (snap(7, wall=10), snap(wall=9), snap(wall=10, mono=9), snap(wall=10, reading_id=first.reading_id)):
        with pytest.raises(ValueError, match="absence"):
            GoneProof(position_ticket=7, first=first, second=second)
    with pytest.raises(ValueError, match="absence"):
        GoneProof(position_ticket=7, first=snap(7), second=snap(wall=10))
    GoneProof(position_ticket=7, first=first, second=snap(wall=10))
