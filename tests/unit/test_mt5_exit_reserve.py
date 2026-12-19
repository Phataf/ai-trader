"""Réserve des sorties dans le quota des lectures : les lectures ordinaires s'arrêtent à 118 par minute et laissent deux
jetons de rafale ; les sorties gardent 81 lectures par minute et par compte. Aucun plafond n'est relevé.

Les nombres sont ceux de la proposition du 2026-12-13. La réserve n'est branchée nulle part."""

from __future__ import annotations

import random
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import pytest

from tests.mt5_support import FakeTime, policy
from traderia.core.contracts.enums import RequestCategory as Q
from traderia.mt5.rate_limit import (
    BudgetJournalError,
    BudgetScope,
    ExitReserve,
    MemoryBudgetJournal,
    MemorySharedBudget,
    RateLimiter,
)

pytestmark = pytest.mark.unit

RESERVE = {Q.INFO: ExitReserve(burst=2, per_minute=81)}
CEILING = 199
ORDINARY = 118
WALL = datetime(2027, 3, 10, 9, 0, tzinfo=UTC)
STEP = 0.05


class World:
    """Temps commun à plusieurs connecteurs, avec un budget partagé."""

    def __init__(self) -> None:
        self.time = FakeTime()
        self.shared = MemorySharedBudget()

    def wall(self) -> datetime:
        return WALL + timedelta(seconds=self.time.now - 1000.0)

    def limiter(
        self,
        name: str = "a",
        *,
        journal: MemoryBudgetJournal | None = None,
        sleep: Callable[[float], None] | None = None,
    ) -> RateLimiter:
        return RateLimiter(
            policy(),
            monotonic=self.time.monotonic,
            sleep=sleep or self.time.sleep,
            journal=journal,
            wall_clock=self.wall,
            shared=self.shared,
            scope=BudgetScope("vps-1", f"terminal-{name}", f"xm-demo-{name}"),
            exit_reserves=RESERVE,
        )


def idle() -> tuple[RateLimiter, World]:
    """Un connecteur au repos depuis assez longtemps pour avoir sa rafale entière."""
    world = World()
    limiter = world.limiter()
    world.time.now += 100
    return limiter, world


def ready(limiter: RateLimiter, *, for_exit: bool = False) -> bool:
    return limiter.wait_seconds(Q.INFO, for_exit=for_exit) == 0.0


def flood(limiter: RateLimiter, world: World, seconds: float) -> list[float]:
    """Lectures ordinaires, autant que permis, pendant ``seconds`` ; rend leurs instants."""
    taken: list[float] = []
    end = world.time.now + seconds
    while world.time.now < end:
        while ready(limiter):
            limiter.acquire(Q.INFO)
            taken.append(world.time.now)
        world.time.now += STEP
    return taken


def busiest_minute(times: list[float]) -> int:
    margin = 1e-6  # le limiteur tolère l'arrondi des flottants au bord de la minute
    return max(sum(1 for t in times if last - 60 + margin < t <= last) for last in times)


def test_ordinary_readings_stop_at_the_share_left_by_the_reserve() -> None:
    limiter, world = idle()
    assert busiest_minute(flood(limiter, world, 180)) == ORDINARY


def test_exits_still_have_their_whole_reserve_when_readings_took_all_they_could() -> None:
    limiter, world = idle()
    flood(limiter, world, 59)
    assert not ready(limiter)
    start = world.time.now
    for _ in range(81):
        limiter.acquire(Q.INFO, for_exit=True)
    assert world.time.now - start < 81 / 3.33 + 0.1  # le débit seul, aucune attente de la minute glissante


def test_one_ordinary_reading_at_a_time_leaves_two_tokens_to_an_exit() -> None:
    limiter, _ = idle()
    assert limiter.acquire(Q.INFO) == 0.0
    assert not ready(limiter)
    assert limiter.acquire(Q.INFO, for_exit=True) == 0.0
    assert limiter.acquire(Q.INFO, for_exit=True) == 0.0
    assert not ready(limiter, for_exit=True)


def test_ordinary_readings_keep_their_usual_pace() -> None:
    limiter, world = idle()
    start = world.time.now
    for _ in range(50):
        limiter.acquire(Q.INFO)
    assert world.time.now - start == pytest.approx(49 / 3.33)


def test_ordinary_readings_wait_until_the_burst_spent_by_an_exit_is_back() -> None:
    limiter, _ = idle()
    for _ in range(3):
        limiter.acquire(Q.INFO, for_exit=True)
    assert limiter.wait_seconds(Q.INFO, for_exit=True) == pytest.approx(1 / 3.33)
    assert limiter.wait_seconds(Q.INFO) == pytest.approx(3 / 3.33)


def test_a_request_is_ordinary_unless_it_says_otherwise() -> None:
    limiter, world = idle()
    flood(limiter, world, 59)
    assert limiter.wait_seconds(Q.INFO) > 0.9  # bien plus que le temps de regagner des jetons : c'est la minute
    assert limiter.wait_seconds(Q.INFO, for_exit=True) == 0.0


def test_exits_may_use_the_whole_quota_and_never_more() -> None:
    limiter, world = idle()
    times: list[float] = []
    for _ in range(400):
        limiter.acquire(Q.INFO, for_exit=True)
        times.append(world.time.now)
    assert busiest_minute(times) == CEILING


@pytest.mark.parametrize("seed", range(8))
def test_no_mix_of_requests_goes_above_either_ceiling(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 (tirage de test)
    limiter, world = idle()
    every: list[float] = []
    ordinary: list[float] = []
    for _ in range(700):
        for_exit = rng.random() < 0.45
        limiter.acquire(Q.INFO, for_exit=for_exit)
        every.append(world.time.now)
        if not for_exit:
            ordinary.append(world.time.now)
        if rng.random() < 0.02:
            world.time.now += rng.uniform(0, 20)
    assert busiest_minute(every) <= CEILING
    assert busiest_minute(ordinary) <= ORDINARY


def test_an_exit_passes_while_an_ordinary_reading_waits() -> None:
    world = World()
    waits: list[float] = []

    def sleep(seconds: float) -> None:
        waits.append(limiter.acquire(Q.INFO, for_exit=True) if not waits else 0.0)
        world.time.now += seconds

    limiter = world.limiter(sleep=sleep)
    world.time.now += 100
    flood(limiter, world, 59)
    assert limiter.acquire(Q.INFO) > 0.0
    assert waits[0] == 0.0


def test_other_categories_are_untouched() -> None:
    limiter, world = idle()
    flood(limiter, world, 59)
    assert limiter.wait_seconds(Q.TRADE) == limiter.wait_seconds(Q.HISTORY) == 0.0
    assert limiter.wait_seconds(Q.PRICE_POLL) == 0.0


def test_a_restart_gives_no_reading_back() -> None:
    world = World()
    journal = MemoryBudgetJournal()
    limiter = world.limiter(journal=journal)
    world.time.now += 100
    flood(limiter, world, 45)
    world.shared = MemorySharedBudget()  # le journal seul doit suffire
    restarted = world.limiter(journal=journal)
    world.time.now += 2  # les jetons reviennent, pas la minute
    assert restarted.wait_seconds(Q.INFO) > 5.0
    assert restarted.wait_seconds(Q.INFO, for_exit=True) == 0.0


def test_a_failed_journal_takes_nothing_from_the_ordinary_share() -> None:
    world = World()
    journal = MemoryBudgetJournal()
    limiter = world.limiter(journal=journal)
    world.time.now += 100
    journal.broken = True
    with pytest.raises(BudgetJournalError):
        limiter.acquire(Q.INFO)
    journal.broken = False
    assert limiter.acquire(Q.INFO) == 0.0


def test_two_processes_of_one_account_share_the_ordinary_ceiling() -> None:
    world = World()
    first, second = world.limiter(), world.limiter()
    world.time.now += 100
    start = world.time.now
    flood(first, world, 59)
    before = world.time.now
    second.acquire(Q.INFO)
    assert world.time.now >= start + 60 - STEP  # la part du compte est prise : il attend la minute suivante
    assert before < start + 60


def test_the_second_process_still_serves_an_exit_at_once() -> None:
    world = World()
    first, second = world.limiter(), world.limiter()
    world.time.now += 100
    flood(first, world, 59)
    assert second.acquire(Q.INFO, for_exit=True) == 0.0


def test_two_other_accounts_reading_all_they_can_take_nothing_from_an_exit() -> None:
    world = World()
    limiters = [world.limiter(name) for name in "abc"]
    world.time.now += 100
    end = world.time.now + 59
    while world.time.now < end:
        for limiter in limiters:
            while ready(limiter):
                limiter.acquire(Q.INFO)
        world.time.now += STEP
    start = world.time.now
    for _ in range(81):
        limiters[0].acquire(Q.INFO, for_exit=True)
    assert world.time.now - start < 81 / 3.33 + 0.1
    assert world.shared.count("system:INFO") <= policy().system[Q.INFO].per_minute


def test_the_three_shares_fit_under_the_system_ceiling() -> None:
    limits = policy()
    assert limits.per_account[Q.INFO].per_minute == CEILING == ORDINARY + 81
    assert limits.system[Q.INFO].per_minute >= 3 * CEILING


@pytest.mark.parametrize(("burst", "per_minute"), [(-1, 81), (2, 0), (2, -1)])
def test_an_absurd_reserve_is_refused(burst: int, per_minute: int) -> None:
    with pytest.raises(ValueError, match="réserve"):
        ExitReserve(burst=burst, per_minute=per_minute)


@pytest.mark.parametrize(("burst", "per_minute"), [(3, 81), (2, 199), (2, 500)])
def test_a_reserve_that_leaves_nothing_to_ordinary_readings_is_refused(burst: int, per_minute: int) -> None:
    time = FakeTime()
    with pytest.raises(ValueError, match="réserve"):
        RateLimiter(
            policy(),
            monotonic=time.monotonic,
            sleep=time.sleep,
            exit_reserves={Q.INFO: ExitReserve(burst=burst, per_minute=per_minute)},
        )


def test_without_a_reserve_nothing_changes() -> None:
    time = FakeTime()
    limiter = RateLimiter(policy(), monotonic=time.monotonic, sleep=time.sleep, exit_reserves={})  # D4 : sans réserve
    time.now += 100
    assert [limiter.acquire(Q.INFO) for _ in range(3)] == [0.0, 0.0, 0.0]
    assert limiter.wait_seconds(Q.INFO) == limiter.wait_seconds(Q.INFO, for_exit=True) > 0.0
