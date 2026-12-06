"""Horloge injectée et contrôlée (jalon 1.1, étape 1)."""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from traderia.core.ports import CheckedClock, ClockRegressionError, FixedClock, SystemClock

SRC = Path(__file__).resolve().parents[2] / "src" / "traderia"
T0 = datetime(2027, 1, 4, 8, 0, tzinfo=UTC)


def test_system_clock_is_utc_aware() -> None:
    assert SystemClock().now().tzinfo is UTC


def test_fixed_clock_refuses_naive_time_and_advances() -> None:
    with pytest.raises(ValueError, match="UTC"):
        FixedClock(datetime(2027, 1, 4))  # noqa: DTZ001
    clock = FixedClock(T0)
    clock.advance(90)
    assert clock.now() == T0 + timedelta(seconds=90)


def test_checked_clock_is_monotonic_within_tolerance() -> None:
    inner = FixedClock(T0)
    clock = CheckedClock(inner, max_backward_seconds=2)
    assert clock.now() == T0
    inner.advance(-1)  # petit recul (synchronisation NTP) : l'heure rendue ne recule pas
    assert clock.now() == T0
    inner.advance(5)
    assert clock.now() == T0 + timedelta(seconds=4)


def test_checked_clock_refuses_a_large_backward_jump() -> None:
    inner = FixedClock(T0)
    clock = CheckedClock(inner, max_backward_seconds=2)
    clock.now()
    inner.advance(-3600)
    with pytest.raises(ClockRegressionError):
        clock.now()


def test_checked_clock_can_start_after_a_persisted_floor() -> None:
    # après un redémarrage, le plancher vient du dernier horodatage persistant (registres, audit)
    clock = CheckedClock(FixedClock(T0), max_backward_seconds=2, floor=T0 + timedelta(hours=1))
    with pytest.raises(ClockRegressionError):
        clock.now()


# Seules exceptions : l'horloge système elle-même, et l'horodatage des identifiants UUIDv7 (ordre de tri, jamais une
# décision métier).
ALLOWED = {"core/ports.py", "core/ids.py"}
FORBIDDEN = re.compile(r"datetime\.now\(|datetime\.utcnow\(|datetime\.today\(|time\.time\(|date\.today\(")


def test_business_code_never_reads_the_system_time_directly() -> None:
    offenders = [
        f"{path.relative_to(SRC)}:{n}"
        for path in SRC.rglob("*.py")
        if path.relative_to(SRC).as_posix() not in ALLOWED
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if FORBIDDEN.search(line)
    ]
    assert offenders == [], "horloge injectée seulement (Clock)"
