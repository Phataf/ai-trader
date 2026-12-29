"""``exit_order`` : la place de chaque sortie due, et combien commencent à un passage (ADR 0024, amendement 2)."""

from __future__ import annotations

from itertools import pairwise

import pytest

from traderia.control_service.exit_order import ExitRank, has_a_turn, rank

pytestmark = pytest.mark.unit


def test_the_order_goes_from_the_most_exposed_to_the_least() -> None:
    line = [
        *(rank(tries, no_stop=True) for tries in (0, 1, 2)),
        rank(0, no_stop=False),
        ExitRank.CANCELLATION,
        rank(1, no_stop=False),
    ]
    assert line == list(ExitRank) and all(before < after for before, after in pairwise(line))


@pytest.mark.parametrize("tries", range(12))
def test_a_cancellation_never_goes_before_a_position_without_a_stop(tries: int) -> None:
    assert rank(tries, no_stop=True) < ExitRank.FIRST_TRY < ExitRank.CANCELLATION


@pytest.mark.parametrize("no_stop", [True, False], ids=["sans-stop", "avec-stop"])
@pytest.mark.parametrize("tries", [2, 3, 50])
def test_after_two_tries_neither_the_number_nor_the_stop_counts(tries: int, no_stop: bool) -> None:
    """Le tour seul décide alors : aucune ne garde la place pour elle."""
    assert rank(tries, no_stop=no_stop) is ExitRank.TRIED_OFTEN


def test_four_closes_start_in_a_pass_and_a_refused_one_only_alone() -> None:
    assert [has_a_turn(0, started=started) for started in range(6)] == [True] * 4 + [False] * 2
    assert [has_a_turn(1, started=started) for started in range(6)] == [True] * 4 + [False] * 2
    assert [has_a_turn(2, started=started) for started in range(3)] == [True, False, False]
