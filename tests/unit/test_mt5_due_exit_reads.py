"""``Mt5Broker.due_exit_reads`` et les places de la minute : la réserve s'ouvre avant la signature, pour une sortie que
le carnet tient pour due, et pour elle seule (ADR 0024, amendement 2)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import pytest

from tests.control_path_support import CONFIG, RING
from tests.mt5_support import FakeTime, policy
from tests.unit.test_mt5_exit_reads import Spy, connected, holding, managing, reads
from traderia.control.exits import ExitDuty
from traderia.core.contracts.enums import ManagementAction, ManagementReason, RequestCategory
from traderia.mt5.adapter import ExitReadsError, Mt5Broker
from traderia.mt5.exit_reads import READS_OF_A_CLOSE
from traderia.mt5.rate_limit import MemoryBudgetJournal, RateLimiter

pytestmark = pytest.mark.unit

INFO = RequestCategory.INFO
WALL = datetime(2027, 3, 10, 9, 0, tzinfo=UTC)
DUTY = ExitDuty(account_ref=CONFIG.account_ref, position_ticket=7, reason=ManagementReason.MISSING_STOP, commands=())


def watched() -> tuple[Mt5Broker, Spy]:
    adapter, _ = connected(holding())
    return adapter, Spy(adapter._limiter)


def test_the_reads_of_a_due_exit_take_the_reserve_and_the_next_ones_do_not() -> None:
    adapter, spy = watched()
    with adapter.due_exit_reads(DUTY):
        reads(adapter)
    assert spy.of(INFO) and all(spy.of(INFO))
    spy.clear()
    reads(adapter)
    assert spy.of(INFO) and not any(spy.of(INFO))


def test_the_block_closes_after_an_error() -> None:
    adapter, spy = watched()
    with pytest.raises(RuntimeError, match="lecture"), adapter.due_exit_reads(DUTY):
        raise RuntimeError("lecture")
    adapter.positions()
    assert spy.of(INFO) == [False]


@pytest.mark.parametrize(
    "duty",
    [
        pytest.param(replace(DUTY, account_ref="autre"), id="autre-compte"),
        pytest.param(cast(Any, object()), id="autre-chose-qu-une-sortie-du-carnet"),
    ],
)
def test_nothing_else_opens_the_block(duty: ExitDuty) -> None:
    adapter, spy = watched()
    with pytest.raises(ExitReadsError, match="carnet"), adapter.due_exit_reads(duty):
        pytest.fail("bloc ouvert")
    adapter.positions()
    assert spy.of(INFO) == [False]


def test_the_two_blocks_never_open_one_inside_the_other() -> None:
    adapter, _ = watched()
    signed = adapter.exit_reads(managing(ManagementAction.CLOSE), RING)
    with adapter.due_exit_reads(DUTY), pytest.raises(ExitReadsError, match="déjà ouvert"), signed:
        pytest.fail("bloc ouvert")
    signed = adapter.exit_reads(managing(ManagementAction.CLOSE), RING)
    with signed, pytest.raises(ExitReadsError, match="déjà ouvert"), adapter.due_exit_reads(DUTY):
        pytest.fail("bloc ouvert")


# --- journal des quotas illisible -------------------------------------------------------------------------------------


def blocked(broken: bool) -> tuple[RateLimiter, FakeTime, MemoryBudgetJournal]:
    time, journal = FakeTime(), MemoryBudgetJournal()
    journal.broken = broken
    limiter = RateLimiter(
        policy(),
        monotonic=time.monotonic,
        sleep=time.sleep,
        journal=journal,
        wall_clock=lambda: WALL + timedelta(seconds=time.monotonic()),
    )
    return limiter, time, journal


def test_during_the_minute_after_an_unread_journal_no_read_before_signing_takes_the_reserve() -> None:
    adapter, _ = connected(holding())
    limiter, time, journal = blocked(broken=True)
    adapter._limiter = limiter
    spy = Spy(limiter)
    assert limiter.journal_unread
    journal.broken = False
    with adapter.due_exit_reads(DUTY):
        adapter.positions()
    assert spy.of(INFO) == [False]  # part ordinaire : elle attend la fin du blocage, comme aujourd'hui
    time.sleep(1.0)
    assert not limiter.journal_unread
    with adapter.due_exit_reads(DUTY):
        adapter.positions()
    assert spy.of(INFO) == [False, True]


# --- places de la minute ----------------------------------------------------------------------------------------------


def test_the_places_of_the_minute_follow_the_two_ceilings_and_take_nothing() -> None:
    limiter, time, _ = blocked(broken=False)
    assert limiter.minute_places(INFO) == 118 and limiter.minute_places(INFO, for_exit=True) == 199
    started = time.monotonic()
    for _ in range(40):
        limiter.acquire(INFO)
    limiter.acquire(INFO, for_exit=True)
    assert time.monotonic() - started < 60.0
    assert limiter.minute_places(INFO) == 78 and limiter.minute_places(INFO, for_exit=True) == 158
    time.sleep(61.0)
    assert limiter.minute_places(INFO) == 118 and limiter.minute_places(INFO, for_exit=True) == 199


def test_the_least_time_of_the_next_reads_follows_the_places_left_in_advance_and_takes_nothing() -> None:
    """Trois lectures d'avance dans le seau, puis 3,33 par seconde. Un minimum : jamais la moyenne."""
    limiter, time, _ = blocked(broken=False)
    rate = float(policy().per_account[INFO].per_second)
    assert limiter.least_seconds(INFO, 5, for_exit=True) == pytest.approx(5 / rate)  # le seau part vide
    time.sleep(10.0)
    started = time.monotonic()
    for requests, missing in ((0, 0), (1, 0), (3, 0), (5, 2), (11, 8)):
        assert limiter.least_seconds(INFO, requests, for_exit=True) == pytest.approx(missing / rate)
    assert limiter.minute_places(INFO, for_exit=True) == 199 and time.monotonic() == started
    for _ in range(3):
        limiter.acquire(INFO, for_exit=True)
    assert time.monotonic() == started  # la mesure n'avait rien pris
    assert limiter.least_seconds(INFO, 5, for_exit=True) == pytest.approx(5 / rate)
    for _ in range(5):
        limiter.acquire(INFO, for_exit=True)
    assert time.monotonic() - started >= 5 / rate - 1e-6  # le temps annoncé est bien le plus court


def test_the_reserve_holds_several_whole_closes() -> None:
    """Une réserve plus petite qu'une fermeture n'en laisserait partir aucune quand la part ordinaire est prise."""
    assert policy().exit_reserves[INFO].per_minute >= 3 * READS_OF_A_CLOSE
