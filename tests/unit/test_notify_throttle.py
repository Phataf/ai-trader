"""Notifications du jalon 1.9 : déduplication et limite de débit, horloge injectée. Tests d'abord."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from traderia.core.ports import FixedClock
from traderia.notify.throttle import Deduplicator, RateLimiter

pytestmark = pytest.mark.unit

START = datetime(2026, 12, 16, 13, 0, tzinfo=UTC)


def test_key_is_new_until_recorded() -> None:
    clock = FixedClock(START)
    dedup = Deduplicator(clock, window_seconds=900)
    assert not dedup.seen("state:api:OK")
    assert not dedup.seen("state:api:OK")  # consulter n'enregistre rien
    dedup.record("state:api:OK")
    assert dedup.seen("state:api:OK")
    assert not dedup.seen("state:api:DEGRADED")


def test_key_expires_after_the_window() -> None:
    clock = FixedClock(START)
    dedup = Deduplicator(clock, window_seconds=900)
    dedup.record("pause:OWNER_CLI")
    clock.advance(899)
    assert dedup.seen("pause:OWNER_CLI")
    clock.advance(1)
    assert not dedup.seen("pause:OWNER_CLI")


def test_recording_again_restarts_the_window() -> None:
    clock = FixedClock(START)
    dedup = Deduplicator(clock, window_seconds=60)
    dedup.record("k")
    clock.advance(50)
    dedup.record("k")
    clock.advance(50)
    assert dedup.seen("k")


def test_rate_limiter_admits_up_to_the_maximum_per_window() -> None:
    clock = FixedClock(START)
    limiter = RateLimiter(clock, max_messages=3, per_seconds=60)
    assert [limiter.admit() for _ in range(4)] == [True, True, True, False]
    clock.advance(59)
    assert not limiter.admit()
    clock.advance(1)
    assert limiter.admit()


def test_rate_limiter_window_slides() -> None:
    clock = FixedClock(START)
    limiter = RateLimiter(clock, max_messages=2, per_seconds=10)
    assert limiter.admit()
    clock.advance(6)
    assert limiter.admit()
    clock.advance(4)  # le premier sort de la fenêtre
    assert limiter.admit()
    assert not limiter.admit()


@pytest.mark.parametrize("window", [0, -1, float("nan"), float("inf")])
def test_invalid_dedup_window_is_refused(window: float) -> None:
    with pytest.raises(ValueError, match="fenêtre"):
        Deduplicator(FixedClock(START), window_seconds=window)


@pytest.mark.parametrize(("count", "per"), [(0, 60), (-1, 60), (3, 0), (3, float("nan"))])
def test_invalid_rate_limit_is_refused(count: int, per: float) -> None:
    with pytest.raises(ValueError, match="débit"):
        RateLimiter(FixedClock(START), max_messages=count, per_seconds=per)
