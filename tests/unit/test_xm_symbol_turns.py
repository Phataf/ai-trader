"""Quel symbole relire avant de juger une intention, et quand (ADR 0058, § 8)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from tests.mt5_support import FakeTime
from traderia.control_service.xm_symbol_turns import SymbolTurns

pytestmark = pytest.mark.unit

A, B, C = "AAA", "BBB", "CCC"
ALL = frozenset({A, B, C})
ONLY_A = frozenset({A})


class Bench:
    def __init__(self, *, limit: int = 30, reading: int = 3, judging: int = 1, most: int = 5) -> None:
        self.time = FakeTime()
        self.turns = SymbolTurns(
            limit=timedelta(seconds=limit),
            reading=timedelta(seconds=reading),
            judging=timedelta(seconds=judging),
            most=most,
            monotonic=self.time.monotonic,
        )

    def read(self, *names: str) -> None:
        for name in names:
            self.turns.begin(name)
            self.turns.done(name)


@pytest.fixture
def bench() -> Bench:
    return Bench()


def test_a_symbol_never_read_is_due(bench: Bench) -> None:
    assert bench.turns.due(ONLY_A) == A and not bench.turns.fresh(A)


def test_a_symbol_still_good_for_the_pass_and_the_judgement_is_not_read_again(bench: Bench) -> None:
    bench.read(A)
    bench.time.now += 25.9
    assert bench.turns.due(ONLY_A) is None and bench.turns.fresh(A)


def test_it_is_due_when_it_would_grow_too_old_before_the_end(bench: Bench) -> None:
    bench.read(A)
    bench.time.now += 26
    assert bench.turns.due(ONLY_A) == A


def test_once_the_pass_is_over_only_the_judgement_is_left(bench: Bench) -> None:
    bench.read(A)
    bench.time.now += 28.9
    assert bench.turns.due(ONLY_A, passed=True) is None
    bench.time.now += 0.1
    assert bench.turns.due(ONLY_A, passed=True) == A
    assert bench.turns.due(frozenset({B}), passed=True) == B  # découvert pendant la passe


def test_it_is_fresh_up_to_the_limit_and_not_after(bench: Bench) -> None:
    bench.read(A)
    bench.time.now += 30
    assert bench.turns.fresh(A)
    bench.time.now += 0.1
    assert not bench.turns.fresh(A)


def test_the_age_of_a_symbol_counts_from_before_the_reading(bench: Bench) -> None:
    bench.turns.begin(A)
    bench.time.now += 2
    bench.turns.done(A)
    bench.time.now += 28.1
    assert not bench.turns.fresh(A)


def test_a_failed_reading_forgets_the_former_one_and_waits_half_of_the_limit(bench: Bench) -> None:
    bench.read(A)
    bench.time.now += 1
    bench.turns.begin(A)
    assert not bench.turns.fresh(A) and bench.turns.due(ONLY_A) is None
    bench.time.now += 14.9
    assert bench.turns.due(ONLY_A) is None
    bench.time.now += 0.1
    assert bench.turns.due(ONLY_A) == A


def test_a_reading_put_off_by_the_quota_is_due_at_once(bench: Bench) -> None:
    bench.read(A)
    bench.turns.begin(A)
    bench.turns.put_off(A)
    assert not bench.turns.fresh(A) and bench.turns.due(ONLY_A) == A


def test_a_failing_symbol_never_holds_the_others(bench: Bench) -> None:
    bench.turns.begin(A)
    assert bench.turns.due(ALL) == B
    bench.read(B, C)
    assert bench.turns.due(ALL) is None


def test_never_read_first_then_the_oldest_then_by_name(bench: Bench) -> None:
    assert bench.turns.due(ALL) == A
    bench.read(B)
    bench.time.now += 1
    bench.read(A)
    bench.time.now += 28
    assert bench.turns.due(ALL) == C
    bench.read(C)
    assert bench.turns.due(ALL) == B


def test_only_the_symbols_asked_for_are_read(bench: Bench) -> None:
    assert bench.turns.due(frozenset()) is None and bench.turns.due(frozenset({C})) == C


def test_a_new_session_forgets_everything(bench: Bench) -> None:
    bench.read(A)
    bench.turns.begin(B)
    bench.turns.forget()
    assert not bench.turns.fresh(A) and bench.turns.due(frozenset({B})) == B


def test_more_symbols_than_allowed_are_told(bench: Bench) -> None:
    names = [f"S{n}" for n in range(6)]
    assert bench.turns.room(frozenset(names[:5])) and not bench.turns.room(frozenset(names))


@pytest.mark.parametrize(
    "over", [{"reading": 29}, {"judging": 27}, {"reading": 0}, {"judging": 0}, {"judging": -1}, {"most": 0}]
)
def test_settings_that_would_never_judge_are_refused(over: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        Bench(**over)
