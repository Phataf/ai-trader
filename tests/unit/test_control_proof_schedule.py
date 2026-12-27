"""Quand refaire une preuve qui manque : tout de suite si quelque chose change, sinon rarement."""

from __future__ import annotations

from datetime import timedelta

import pytest

from traderia.control.proof_schedule import AFTER_A_FAILURE, AGAIN, ProofSchedule

pytestmark = pytest.mark.unit


class Bench:
    def __init__(self) -> None:
        self.now = 1_000.0
        self.schedule = ProofSchedule(lambda: self.now)

    def waits(self, question: str) -> float:
        """Secondes avant que cette question soit due, sans rien lire."""
        begun = self.now
        while not self.schedule.due(question):
            self.now += 1
        return self.now - begun


@pytest.fixture
def bench() -> Bench:
    return Bench()


def test_a_first_question_is_due_at_once(bench: Bench) -> None:
    assert bench.waits("a") == 0


def test_the_same_question_is_read_again_after_a_minute(bench: Bench) -> None:
    for _ in range(3):
        bench.schedule.read("a")
        assert bench.waits("a") == 60


def test_failures_wait_longer_and_longer_then_a_minute(bench: Bench) -> None:
    waited = []
    for _ in range(5):
        bench.schedule.failed("a")
        waited.append(bench.waits("a"))
    assert waited == [10, 20, 40, 60, 60]


def test_a_success_forgets_the_failures(bench: Bench) -> None:
    for _ in range(3):
        bench.schedule.failed("a")
    bench.schedule.read("a")
    bench.schedule.failed("a")
    assert bench.waits("a") == 10


@pytest.mark.parametrize("failed", [False, True], ids=["lue", "en-echec"])
def test_a_new_question_never_waits(bench: Bench, failed: bool) -> None:
    (bench.schedule.failed if failed else bench.schedule.read)("a")
    assert not bench.schedule.due("a") and bench.schedule.due("b")
    bench.schedule.failed("b")
    assert bench.waits("b") == 10  # ses propres échecs seulement


def test_no_wait_is_longer_than_the_steady_one() -> None:
    assert max(*AFTER_A_FAILURE, AGAIN) == AGAIN == timedelta(seconds=60)
