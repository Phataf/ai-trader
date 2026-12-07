"""Ordonnanceur à priorités du fil unique : commandes, puis réconciliation, puis collecte ; un travail sans budget ne
bloque pas les autres ; une commande imminente n'est pas doublée ; fermeture sans transmission ; fil unique."""

from __future__ import annotations

import threading

import pytest

from tests.mt5_support import FakeTime, policy
from traderia.core.contracts.enums import RequestCategory
from traderia.mt5.rate_limit import RateLimiter
from traderia.mt5.scheduler import CallPriority, PriorityCallScheduler, SchedulerClosedError

pytestmark = pytest.mark.unit


def scheduler() -> tuple[PriorityCallScheduler, RateLimiter, FakeTime]:
    time = FakeTime()
    limiter = RateLimiter(policy(), monotonic=time.monotonic, sleep=time.sleep)
    time.now += 100  # rafales reconstituées
    return PriorityCallScheduler(limiter), limiter, time


def test_commands_run_before_reconciliation_and_collection() -> None:
    sched, limiter, _ = scheduler()
    order: list[str] = []

    def job(name: str, category: RequestCategory) -> None:
        limiter.acquire(category)  # comme l'adaptateur : le travail consomme son budget
        order.append(name)

    sched.submit(CallPriority.BACKGROUND, RequestCategory.INFO, lambda: job("background", RequestCategory.INFO))
    sched.submit(CallPriority.COLLECTION, RequestCategory.INFO, lambda: job("collection", RequestCategory.INFO))
    sched.submit(CallPriority.RECONCILIATION, RequestCategory.INFO, lambda: job("reconciliation", RequestCategory.INFO))
    sched.submit(CallPriority.COMMAND, RequestCategory.ORDER_CHECK, lambda: job("command", RequestCategory.ORDER_CHECK))
    while sched.run_ready():
        pass
    assert order == ["command", "reconciliation", "collection", "background"]
    assert sched.pending == 0


def test_a_job_without_budget_does_not_block_lower_priorities() -> None:
    sched, limiter, _ = scheduler()
    limiter.acquire(RequestCategory.HISTORY)  # rafale HISTORY (1) consommée
    ran: list[str] = []
    sched.submit(CallPriority.RECONCILIATION, RequestCategory.HISTORY, lambda: ran.append("history"))
    sched.submit(CallPriority.COLLECTION, RequestCategory.INFO, lambda: ran.append("info"))
    assert sched.run_ready()
    assert ran == ["info"]


def test_an_imminent_command_is_not_overtaken() -> None:
    sched, limiter, time = scheduler()
    for _ in range(2):
        limiter.acquire(RequestCategory.ORDER_CHECK)  # rafale (2) consommée : prochain jeton dans ~1,5 s
    ran: list[str] = []
    command = sched.submit(CallPriority.COMMAND, RequestCategory.ORDER_CHECK, lambda: ran.append("command"))
    sched.submit(CallPriority.COLLECTION, RequestCategory.INFO, lambda: ran.append("info"))
    assert not sched.run_ready()  # la collecte attend : la commande passe d'abord
    time.now += 2
    assert sched.run_ready()
    assert ran == ["command"] and command.done()


def test_a_distant_command_lets_other_work_proceed() -> None:
    sched, limiter, _ = scheduler()
    limiter.acquire(RequestCategory.TRADE)  # rafale TRADE (1) consommée : prochain jeton dans ~3 s
    ran: list[str] = []
    sched.submit(CallPriority.COMMAND, RequestCategory.TRADE, lambda: ran.append("trade"))
    sched.submit(CallPriority.COLLECTION, RequestCategory.INFO, lambda: ran.append("info"))
    assert sched.run_ready()
    assert ran == ["info"]


def test_errors_are_relayed_and_cancelled_jobs_skipped() -> None:
    sched, _, _ = scheduler()

    def boom() -> None:
        raise RuntimeError("échec")

    failing = sched.submit(CallPriority.COLLECTION, RequestCategory.INFO, boom)
    cancelled = sched.submit(CallPriority.COMMAND, RequestCategory.INFO, lambda: 1)
    assert cancelled.cancel()
    assert sched.run_ready()
    with pytest.raises(RuntimeError, match="échec"):
        failing.result(timeout=0)
    assert sched.pending == 0


def test_close_cancels_pending_jobs_as_certainly_not_sent() -> None:
    sched, _, _ = scheduler()
    pending = sched.submit(CallPriority.COMMAND, RequestCategory.TRADE, lambda: "sent")
    sched.close()
    with pytest.raises(SchedulerClosedError):
        pending.result(timeout=0)
    late = sched.submit(CallPriority.COMMAND, RequestCategory.TRADE, lambda: "sent")
    with pytest.raises(SchedulerClosedError):
        late.result(timeout=0)


def test_jobs_run_on_the_serving_thread() -> None:
    sched, _, _ = scheduler()
    stop = threading.Event()
    worker = threading.Thread(target=sched.serve, args=(stop,), daemon=True)
    worker.start()
    try:
        ident = sched.submit(CallPriority.COLLECTION, RequestCategory.INFO, threading.get_ident).result(timeout=5)
        assert ident == worker.ident != threading.get_ident()
    finally:
        stop.set()
        sched.close()
        worker.join(timeout=5)
    assert not worker.is_alive()
