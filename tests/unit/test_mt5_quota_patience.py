"""Une lecture qui rend la main au lieu d'attendre le quota, avec le vrai limiteur."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from tests.factories import NOW
from tests.mt5_support import FakeTime, policy
from traderia.core.contracts.enums import RequestCategory
from traderia.core.ports import BrokerError
from traderia.mt5.quota_patience import BRIEF, QuotaBusyError, QuotaPatience
from traderia.mt5.rate_limit import BudgetScope, MemorySharedBudget, RateLimiter

pytestmark = pytest.mark.unit

INFO, HISTORY = RequestCategory.INFO, RequestCategory.HISTORY


class Bench:
    def __init__(self) -> None:
        self.time = FakeTime()
        self.patience = QuotaPatience(self.time.sleep)
        self.shared = MemorySharedBudget()
        self.scope = BudgetScope(vps_ref="poste", terminal_ref="terminal", account_ref="xm-demo-a")
        self.limiter = RateLimiter(
            policy(),
            monotonic=self.time.monotonic,
            sleep=self.patience,
            wall_clock=self.wall,
            shared=self.shared,
            scope=self.scope,
        )
        self.time.now += 5  # les seaux démarrent vides

    def wall(self) -> datetime:
        return NOW + timedelta(seconds=self.time.now)

    def exhaust(self, category: RequestCategory) -> None:
        """Prend toute la part ordinaire de la minute."""
        while self.limiter.wait_seconds(category) <= BRIEF.total_seconds():
            self.limiter.acquire(category)

    def taken(self, category: RequestCategory) -> int:
        return self.shared.count(f"account:{self.scope.account_ref}:{category}")


@pytest.fixture
def bench() -> Bench:
    return Bench()


def test_an_exhausted_quota_hands_back_at_once_and_takes_nothing(bench: Bench) -> None:
    bench.exhaust(INFO)
    at, taken = bench.time.now, bench.taken(INFO)
    with pytest.raises(QuotaBusyError), bench.patience.brief():
        bench.limiter.acquire(INFO)
    assert (bench.time.now, bench.taken(INFO)) == (at, taken) and taken > 0


def test_the_quota_shared_by_the_machine_hands_back_too(bench: Bench) -> None:
    """Un autre programme du poste a tout pris : ``wait_seconds`` ne le voit pas, la réservation si."""
    ceiling = policy().system[HISTORY].per_minute
    for _ in range(ceiling):
        assert bench.shared.reserve({f"system:{HISTORY}": ceiling}, bench.wall()) == 0
    assert bench.limiter.wait_seconds(HISTORY) == 0
    at = bench.time.now
    with pytest.raises(QuotaBusyError), bench.patience.brief():
        bench.limiter.acquire(HISTORY)
    assert bench.time.now == at


def test_an_exit_still_has_its_reserve_when_the_ordinary_share_is_gone(bench: Bench) -> None:
    bench.exhaust(INFO)
    with pytest.raises(QuotaBusyError), bench.patience.brief():
        bench.limiter.acquire(INFO)
    assert bench.limiter.acquire(INFO, for_exit=True) < BRIEF.total_seconds()


def test_outside_a_brief_reading_nothing_changes(bench: Bench) -> None:
    bench.exhaust(INFO)
    assert bench.limiter.acquire(INFO) > BRIEF.total_seconds()


def test_a_whole_proof_fits_in_a_brief_reading(bench: Bench) -> None:
    """Positions, ordres en attente, puis les deux historiques, quota libre."""
    with bench.patience.brief():
        for category in (INFO, INFO, HISTORY, HISTORY):
            bench.limiter.acquire(category)


def test_the_waits_of_one_reading_add_up() -> None:
    time = FakeTime()
    patience = QuotaPatience(time.sleep)
    with pytest.raises(QuotaBusyError), patience.brief():
        for _ in range(3):
            patience(0.9)
    assert time.sleeps == [0.9, 0.9]
    patience(30)  # le bloc est fini, même après un refus
    with patience.brief():
        patience(0.9)


def test_brief_readings_never_nest() -> None:
    patience = QuotaPatience(FakeTime().sleep)
    with patience.brief(), pytest.raises(RuntimeError, match="déjà ouvert"), patience.brief():
        pass


def test_a_refused_reading_is_a_known_error_of_the_broker_port() -> None:
    assert issubclass(QuotaBusyError, BrokerError)
