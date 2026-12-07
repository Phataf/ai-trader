"""Limiteur de requêtes : seaux vides au démarrage, débit, rafale, plafond par minute, limite par symbole."""

from __future__ import annotations

import pytest

from tests.mt5_support import FakeTime, policy
from traderia.core.contracts.enums import RequestCategory
from traderia.mt5.rate_limit import RateLimiter

pytestmark = pytest.mark.unit


def limiter() -> tuple[RateLimiter, FakeTime]:
    time = FakeTime()
    return RateLimiter(policy(), monotonic=time.monotonic, sleep=time.sleep), time


def test_buckets_start_empty_after_restart() -> None:
    rl, time = limiter()
    waited = rl.acquire(RequestCategory.TRADE)
    assert waited == pytest.approx(1 / 0.33)  # aucune rafale offerte par un redémarrage
    assert time.sleeps


def test_trade_rate_never_exceeds_the_terminal_share() -> None:
    rl, time = limiter()
    start = time.now
    for _ in range(10):
        rl.acquire(RequestCategory.TRADE)
    assert time.now - start >= 10 / 0.33 - 1e-6


def test_burst_is_available_after_idle_time() -> None:
    rl, time = limiter()
    time.now += 100  # inactivité : la rafale se reconstitue (3 pour INFO)
    for _ in range(3):
        assert rl.acquire(RequestCategory.INFO) == 0
    assert rl.acquire(RequestCategory.INFO) > 0


def test_per_minute_ceiling() -> None:
    rl, time = limiter()
    start = time.now
    for _ in range(200):  # INFO : 199 par minute au plus
        rl.acquire(RequestCategory.INFO)
    assert time.now - start >= 60


def test_price_poll_is_limited_per_symbol() -> None:
    rl, time = limiter()
    assert rl.acquire(RequestCategory.PRICE_POLL, "AAA") == pytest.approx(1.0)  # seau du symbole créé vide
    assert rl.acquire(RequestCategory.PRICE_POLL, "AAA") == pytest.approx(1.0)  # une interrogation par seconde
    rl.acquire(RequestCategory.PRICE_POLL, "BBB")
    time.now += 100
    assert rl.acquire(RequestCategory.PRICE_POLL, "AAA") == 0
    assert rl.acquire(RequestCategory.PRICE_POLL, "BBB") == 0  # autre symbole : son propre seau
    assert rl.acquire(RequestCategory.PRICE_POLL, "AAA") == pytest.approx(1.0)
