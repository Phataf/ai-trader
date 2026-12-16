"""D4-bis (maintenue par le propriétaire, V25) : un limiteur qui ne peut pas lire son journal des budgets démarre
bloqué pendant 60 s pour les requêtes ordinaires, TRADE et ORDER_CHECK compris ; il ne reprend qu'après cette période
ET une nouvelle lecture réussie du journal. Pendant le blocage, les sorties restent possibles dans la seule réserve des
sorties. Aucun redémarrage ne remet les quotas à zéro. Horloges simulées (monotone et murale), injectées.
"""

from __future__ import annotations

import inspect
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta

import pytest

from tests.mt5_support import FakeTime, policy
from traderia.core.contracts.enums import RequestCategory
from traderia.mt5 import rate_limit
from traderia.mt5.rate_limit import BudgetEntry, MemoryBudgetJournal, RateLimiter

pytestmark = pytest.mark.unit

Q = RequestCategory
WALL = datetime(2027, 3, 10, 9, 0, tzinfo=UTC)
BLOCK = 60.0
TRADE_RESERVE = 6  # config/compliance.yaml, exit_reserves.TRADE.per_minute
ORDINARY_TRADE = 3  # part du connecteur (9) moins la réserve (6)


class Journal(MemoryBudgetJournal):
    """Journal dont la lecture peut échouer seule (historique incomplet), l'écriture restant possible."""

    def __init__(self) -> None:
        super().__init__()
        self.unreadable = False
        self.reads = 0

    def since(self, start_utc: datetime) -> Sequence[BudgetEntry] | None:
        self.reads += 1
        return None if self.unreadable else super().since(start_utc)


class Clocks:
    def __init__(self) -> None:
        self.time = FakeTime()
        self.origin = self.time.now

    def wall(self) -> datetime:
        return WALL + timedelta(seconds=self.time.now - self.origin)

    def limiter(self, journal: MemoryBudgetJournal) -> RateLimiter:
        return RateLimiter(
            policy(), monotonic=self.time.monotonic, sleep=self.time.sleep, journal=journal, wall_clock=self.wall
        )


def _unreadable() -> tuple[Journal, Clocks, RateLimiter]:
    journal = Journal()
    journal.unreadable = True
    clocks = Clocks()
    return journal, clocks, clocks.limiter(journal)


# --- 60 s de blocage pour les requêtes ordinaires -------------------------------------------------------------------


@pytest.mark.parametrize("category", list(RequestCategory))
def test_an_unreadable_journal_blocks_every_ordinary_request_for_60_seconds(category: RequestCategory) -> None:
    _, _, limiter = _unreadable()
    assert limiter.wait_seconds(category) == pytest.approx(BLOCK)


def test_trade_and_order_check_wait_the_whole_period() -> None:
    for category in (Q.TRADE, Q.ORDER_CHECK):
        journal, clocks, limiter = _unreadable()
        journal.unreadable = False  # la relecture réussira, mais pas avant la fin de la période
        start = clocks.time.now
        limiter.acquire(category)
        assert clocks.time.now - start == pytest.approx(BLOCK)


def test_order_check_has_no_exit_reserve_and_stays_blocked_even_for_an_exit() -> None:
    _, _, limiter = _unreadable()
    assert limiter.wait_seconds(Q.ORDER_CHECK, for_exit=True) == pytest.approx(BLOCK)


# --- reprise : après la période ET une nouvelle lecture -------------------------------------------------------------


def test_nothing_resumes_while_the_journal_stays_unreadable() -> None:
    journal, clocks, limiter = _unreadable()
    reads = journal.reads
    clocks.time.now += BLOCK
    assert limiter.wait_seconds(Q.TRADE) == pytest.approx(BLOCK)  # relecture tentée, en échec : nouvelle période
    assert journal.reads == reads + 1
    assert not journal.entries  # rien n'a été pris


def test_a_failed_reread_blocks_another_full_period_before_the_next_read() -> None:
    journal, clocks, limiter = _unreadable()
    clocks.time.now += BLOCK
    assert limiter.wait_seconds(Q.TRADE) == pytest.approx(BLOCK)
    journal.unreadable = False
    clocks.time.now += 30.0
    reads = journal.reads
    assert limiter.wait_seconds(Q.TRADE) == pytest.approx(30.0)  # journal revenu, mais aucune lecture avant la fin
    assert journal.reads == reads
    clocks.time.now += 30.0
    assert limiter.wait_seconds(Q.TRADE) == 0.0  # fin de la période et relecture réussie
    assert journal.reads == reads + 1


def test_the_reread_restores_the_debt_of_the_last_minute() -> None:
    journal, clocks, limiter = _unreadable()
    clocks.time.now += BLOCK - 10.0
    for _ in range(ORDINARY_TRADE):  # un autre processus a usé la part ordinaire, il y a moins d'une minute
        journal.record(("account:TRADE:ordinary",), clocks.wall())
    clocks.time.now += 10.0
    journal.unreadable = False
    start = clocks.time.now
    limiter.acquire(Q.TRADE)
    assert clocks.time.now - start == pytest.approx(50.0)  # la plus ancienne des trois sort à +50 s


def test_after_a_successful_reread_requests_flow_normally() -> None:
    journal, clocks, limiter = _unreadable()
    clocks.time.now += BLOCK
    journal.unreadable = False
    assert limiter.acquire(Q.INFO) == 0.0
    assert limiter.acquire(Q.TRADE) == 0.0


# --- sorties dans la réserve pendant le blocage ---------------------------------------------------------------------


def test_exits_remain_possible_during_the_block_within_the_reserve() -> None:
    _, clocks, limiter = _unreadable()
    start = clocks.time.now
    for _ in range(TRADE_RESERVE):
        limiter.acquire(Q.TRADE, for_exit=True)
    assert clocks.time.now - start < BLOCK  # six sorties avant la fin du blocage
    assert limiter.wait_seconds(Q.TRADE) > 0.0  # l'ordinaire reste bloqué
    elapsed = clocks.time.now - start
    assert limiter.wait_seconds(Q.TRADE, for_exit=True) >= BLOCK - elapsed - 1e-6  # réserve épuisée : rien de plus


def test_info_exits_use_their_own_reserve_during_the_block() -> None:
    _, clocks, limiter = _unreadable()
    assert limiter.wait_seconds(Q.INFO) == pytest.approx(BLOCK)
    assert limiter.wait_seconds(Q.INFO, for_exit=True) < 1.0


def test_exits_taken_during_the_block_are_journaled_and_counted_after_the_reread() -> None:
    journal, clocks, limiter = _unreadable()
    exits = []
    for _ in range(TRADE_RESERVE):
        limiter.acquire(Q.TRADE, for_exit=True)
        exits.append(clocks.time.now)
    assert sum(entry.key == "account:TRADE:connector" for entry in journal.entries) == TRADE_RESERVE
    for _ in range(9 - TRADE_RESERVE):  # un autre processus complète la part du connecteur (9 par minute)
        journal.record(("account:TRADE:connector",), clocks.wall())
    journal.unreadable = False
    clocks.time.now = clocks.origin + BLOCK
    start = clocks.time.now
    limiter.acquire(Q.TRADE)  # part ordinaire libre, mais 9 dans la minute : attendre la plus ancienne sortie
    assert clocks.time.now - start == pytest.approx(exits[0] + 60.0 - start)


# --- aucun redémarrage ne remet les quotas à zéro -------------------------------------------------------------------


def test_a_restart_never_resets_the_quotas() -> None:
    journal = Journal()
    clocks = Clocks()
    first = clocks.limiter(journal)
    for _ in range(ORDINARY_TRADE):
        first.acquire(Q.TRADE)
    second = clocks.limiter(journal)  # redémarrage : même journal
    assert second.wait_seconds(Q.TRADE) > 30.0  # part ordinaire encore usée
    third = clocks.limiter(journal)  # second redémarrage aussitôt
    assert third.wait_seconds(Q.TRADE) == pytest.approx(second.wait_seconds(Q.TRADE))


def test_a_restart_during_the_block_does_not_shorten_it() -> None:
    journal, clocks, _ = _unreadable()
    clocks.time.now += 40.0
    restarted = clocks.limiter(journal)  # journal toujours illisible
    assert restarted.wait_seconds(Q.TRADE) == pytest.approx(BLOCK)


# --- horloges injectées --------------------------------------------------------------------------------------------


def test_the_limiter_reads_only_injected_clocks() -> None:
    source = inspect.getsource(rate_limit)
    for forbidden in ("datetime.now(", "time.time(", "time.monotonic(", "utcnow("):
        assert forbidden not in source, forbidden
