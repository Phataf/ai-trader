"""Limiteur de requêtes : seaux vides au démarrage, débit, rafale, plafond par minute, limite par symbole ; ni un
redémarrage (journal des budgets) ni une reconnexion ne rendent de budget ; accès concurrents sûrs ; le budget partagé
empêche un terminal de trop ou un processus en double de dépasser les plafonds globaux."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from tests.fake_broker_support import FX, LOGIN, PASSWORD, SERVER, make_broker
from tests.mt5_support import FakeTime, make_adapter, policy
from traderia.core.contracts.enums import RequestCategory
from traderia.mt5.rate_limit import (
    BudgetJournalError,
    BudgetScope,
    MemoryBudgetJournal,
    MemorySharedBudget,
    RateLimiter,
)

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
    time = FakeTime()
    rl = RateLimiter(policy(), monotonic=time.monotonic, sleep=time.sleep, exit_reserves={})  # sans réserve (D4)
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
    assert rl.acquire(RequestCategory.INFO, for_exit=True) == 0  # D4 : les deux derniers jetons, aux sorties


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


# ------------------------------------------------------------------ accès concurrents et budget partagé (ADR 0024)


def max_per_minute(times: list[datetime]) -> int:
    ordered = sorted(times)
    best, start = 0, 0
    for end, at in enumerate(ordered):
        while (at - ordered[start]).total_seconds() >= 60:
            start += 1
        best = max(best, end - start + 1)
    return best


def test_concurrent_threads_never_exceed_the_terminal_ceiling() -> None:
    journal, time = MemoryBudgetJournal(), FakeTime()
    rl = RateLimiter(policy(), monotonic=time.monotonic, sleep=time.sleep, journal=journal, wall_clock=Wall(time))
    barrier = threading.Barrier(6)

    def worker() -> None:
        barrier.wait()
        for _ in range(8):
            rl.acquire(RequestCategory.TRADE)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    taken = [e.at_utc for e in journal.entries if e.key == "terminal:TRADE"]
    assert len(taken) == 48  # chaque requête comptée une fois, aucune perdue
    assert max_per_minute(taken) <= policy().per_terminal[RequestCategory.TRADE].per_minute


class RecordingShared(MemorySharedBudget):
    def __init__(self) -> None:
        super().__init__()
        self.reserved: dict[str, list[datetime]] = {}
        self.refusals = 0

    def reserve(self, ceilings: Mapping[str, int], at_utc: datetime) -> float:
        wait = super().reserve(ceilings, at_utc)
        if wait > 0:
            self.refusals += 1
        else:
            for key in ceilings:
                self.reserved.setdefault(key, []).append(at_utc)
        return wait


def connectors(shared: MemorySharedBudget, scopes: list[BudgetScope]) -> list[RateLimiter]:
    time = FakeTime()  # un temps commun : les connecteurs tournent en même temps
    wall = Wall(time)
    return [
        RateLimiter(policy(), monotonic=time.monotonic, sleep=time.sleep, wall_clock=wall, shared=shared, scope=scope)
        for scope in scopes
    ]


def test_a_terminal_too_many_cannot_exceed_the_vps_ceiling() -> None:
    shared = RecordingShared()
    scopes = [BudgetScope("vps-1", f"terminal-{i}", f"xm-demo-{i}") for i in range(4)]  # 4 parts de 1/3 : trop
    limiters = connectors(shared, scopes)
    for _ in range(30):
        for rl in limiters:
            rl.acquire(RequestCategory.TRADE)
    ceiling = policy().per_vps[RequestCategory.TRADE].per_minute
    assert max_per_minute(shared.reserved["vps:vps-1:TRADE"]) <= ceiling
    assert max_per_minute(shared.reserved["system:TRADE"]) <= policy().system[RequestCategory.TRADE].per_minute
    # D4 : la part du connecteur tient TRADE (9 par compte) ; 4 x 9 = 36 < 60, TRADE n'atteint plus le plafond du VPS.
    for scope in scopes:
        connector = shared.reserved[f"account:{scope.account_ref}:TRADE:connector"]
        assert max_per_minute(connector) <= policy().connector_per_minute(RequestCategory.TRADE)
    refused_before = shared.refusals
    for _ in range(60):  # ORDER_CHECK, hors des parts du gardien : 4 parts de 39 > 120
        for rl in limiters:
            rl.acquire(RequestCategory.ORDER_CHECK)
    ceiling = policy().per_vps[RequestCategory.ORDER_CHECK].per_minute
    assert max_per_minute(shared.reserved["vps:vps-1:ORDER_CHECK"]) <= ceiling
    assert (
        max_per_minute(shared.reserved["system:ORDER_CHECK"]) <= policy().system[RequestCategory.ORDER_CHECK].per_minute
    )
    assert shared.refusals > refused_before  # les compteurs locaux seuls auraient laissé passer


def test_a_duplicate_process_shares_the_terminal_and_account_budget() -> None:
    shared = RecordingShared()
    scope = BudgetScope("vps-1", "terminal-a", "xm-demo-a")
    first, second = connectors(shared, [scope, scope])
    for _ in range(25):
        first.acquire(RequestCategory.TRADE)
        second.acquire(RequestCategory.TRADE)
    ceiling = policy().per_terminal[RequestCategory.TRADE].per_minute
    assert max_per_minute(shared.reserved["terminal:terminal-a:TRADE"]) <= ceiling
    assert max_per_minute(shared.reserved["account:xm-demo-a:TRADE"]) <= ceiling


def test_an_unavailable_shared_budget_means_no_call() -> None:
    shared, journal, time = MemorySharedBudget(), MemoryBudgetJournal(), FakeTime()
    rl = RateLimiter(
        policy(),
        monotonic=time.monotonic,
        sleep=time.sleep,
        journal=journal,
        wall_clock=Wall(time),
        shared=shared,
        scope=BudgetScope("vps-1", "terminal-a", "xm-demo-a"),
    )
    time.now += 100
    shared.broken = True
    with pytest.raises(BudgetJournalError):
        rl.acquire(RequestCategory.INFO)
    assert not journal.entries  # ni journalisé ni compté : l'appel n'a pas eu lieu
    shared.broken = False
    assert rl.acquire(RequestCategory.INFO) == 0  # le jeton n'avait pas été consommé
    assert shared.count("account:xm-demo-a:INFO") == 1


def test_shared_budget_requires_its_scope_and_a_wall_clock() -> None:
    time = FakeTime()
    with pytest.raises(ValueError, match="partagé"):
        RateLimiter(policy(), monotonic=time.monotonic, sleep=time.sleep, shared=MemorySharedBudget())
    with pytest.raises(ValueError, match="partagé"):
        RateLimiter(
            policy(),
            monotonic=time.monotonic,
            sleep=time.sleep,
            shared=MemorySharedBudget(),
            scope=BudgetScope("vps-1", "t", "a"),
        )
