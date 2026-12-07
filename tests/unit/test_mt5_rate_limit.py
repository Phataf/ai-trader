"""Limiteur de requêtes : seaux vides au démarrage, débit, rafale, plafond par minute, limite par symbole ; ni un
redémarrage (journal des budgets) ni une reconnexion ne rendent de budget."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from tests.fake_broker_support import FX, LOGIN, PASSWORD, SERVER, make_broker
from tests.mt5_support import FakeTime, make_adapter, policy
from traderia.core.contracts.enums import RequestCategory
from traderia.mt5.rate_limit import BudgetJournalError, MemoryBudgetJournal, RateLimiter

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


# ------------------------------------------------------------------ redémarrage, reconnexion, journal des budgets

WALL = datetime(2027, 3, 10, 9, 0, tzinfo=UTC)


class Wall:
    """Horloge murale liée au temps monotone simulé."""

    def __init__(self, time: FakeTime) -> None:
        self._time, self._origin = time, time.now

    def __call__(self) -> datetime:
        return WALL + timedelta(seconds=self._time.now - self._origin)


def restarted(journal: MemoryBudgetJournal) -> tuple[RateLimiter, FakeTime]:
    time = FakeTime()
    return RateLimiter(
        policy(), monotonic=time.monotonic, sleep=time.sleep, journal=journal, wall_clock=Wall(time)
    ), time


def seed(journal: MemoryBudgetJournal, key: str, ages: list[float]) -> None:
    for age in ages:
        journal.record((key,), WALL - timedelta(seconds=age))


def test_restart_restores_the_minute_window_from_the_journal() -> None:
    journal = MemoryBudgetJournal()
    seed(journal, "account:HISTORY", [30.0 - i * 0.29 for i in range(99)])  # 99 requêtes sur les 30 dernières secondes
    rl, _ = restarted(journal)
    assert rl.wait_seconds(RequestCategory.HISTORY) == pytest.approx(30.0)  # la plus ancienne sort à +30 s
    assert rl.acquire(RequestCategory.HISTORY) == pytest.approx(30.0)
    assert rl.wait_seconds(RequestCategory.INFO) < 1.0  # autre catégorie : aucune dette


def test_unreadable_journal_assumes_a_full_minute() -> None:
    journal = MemoryBudgetJournal()
    journal.broken = True
    rl, _ = restarted(journal)
    for category in RequestCategory:
        assert rl.wait_seconds(category) == pytest.approx(60.0)


def test_entries_from_the_future_count_as_now() -> None:
    journal = MemoryBudgetJournal()
    seed(journal, "terminal:TRADE", [-3600.0] * 19)  # horloge murale reculée depuis l'écriture
    rl, _ = restarted(journal)
    assert rl.wait_seconds(RequestCategory.TRADE) == pytest.approx(60.0)


def test_requests_are_journaled_before_being_counted() -> None:
    journal = MemoryBudgetJournal()
    rl, time = restarted(journal)
    time.now += 100
    rl.acquire(RequestCategory.PRICE_POLL, "AAA")
    assert {e.key for e in journal.entries} == {
        "terminal:PRICE_POLL",
        "account:PRICE_POLL",
        "symbol:PRICE_POLL:AAA",
    }
    journal.broken = True
    with pytest.raises(BudgetJournalError):
        rl.acquire(RequestCategory.INFO)
    journal.broken = False
    assert rl.acquire(RequestCategory.INFO) == 0  # la requête refusée n'a rien consommé (rafale intacte)
    assert rl.acquire(RequestCategory.INFO) == 0


def test_symbol_buckets_are_restored_lazily() -> None:
    journal = MemoryBudgetJournal()
    seed(journal, "symbol:PRICE_POLL:AAA", [10.0] * 60)  # plafond par minute du symbole atteint il y a 10 s
    rl, time = restarted(journal)
    time.now += 20  # premier usage du symbole 20 s après le démarrage
    assert rl.wait_seconds(RequestCategory.PRICE_POLL, "AAA") == pytest.approx(30.0)
    assert rl.wait_seconds(RequestCategory.PRICE_POLL, "BBB") == pytest.approx(1.0)  # seau vide, sans dette


def test_journal_and_wall_clock_go_together() -> None:
    time = FakeTime()
    with pytest.raises(ValueError, match="vont ensemble"):
        RateLimiter(policy(), monotonic=time.monotonic, sleep=time.sleep, journal=MemoryBudgetJournal())


def test_reconnection_keeps_the_budgets() -> None:
    broker = make_broker(connect=False)
    adapter, _, time = make_adapter(broker)
    adapter.connect(LOGIN, SERVER, PASSWORD)
    broker.push_tick(FX, Decimal("1.1"), Decimal("1.1002"))
    adapter.last_tick(FX)
    adapter.mark_lost()
    adapter.connect(LOGIN, SERVER, PASSWORD)
    before = len(time.sleeps)
    adapter.last_tick(FX)
    assert len(time.sleeps) > before  # le seau du symbole est resté vide : une interrogation par seconde
