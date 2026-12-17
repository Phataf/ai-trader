"""Ordonnanceur à priorités du fil unique : réduction du risque, puis réconciliation, puis entrées, puis collecte ; un
travail sans budget ne bloque pas les autres ; aucune privation indéfinie ; entrées bloquées sans toucher aux
protections ; fermeture sans transmission ; fil unique."""

from __future__ import annotations

import threading
from decimal import Decimal

import pytest

from tests.fake_broker_support import COMMENT, FX, MAGIC
from tests.mt5_support import FakeTime, policy
from traderia.core.contracts.enums import RequestCategory, Side
from traderia.core.ports import BrokerOrderType, BrokerPosition, BrokerRequest, TradeAction
from traderia.mt5.rate_limit import RateLimiter
from traderia.mt5.scheduler import (
    CallPriority,
    CommandKind,
    EntriesBlockedError,
    PriorityCallScheduler,
    SchedulerClosedError,
    classify_request,
)

pytestmark = pytest.mark.unit

REDUCE = CommandKind.RISK_REDUCING
INCREASE = CommandKind.RISK_INCREASING


def scheduler() -> tuple[PriorityCallScheduler, RateLimiter, FakeTime]:
    time = FakeTime()
    limiter = RateLimiter(policy(), monotonic=time.monotonic, sleep=time.sleep, exit_reserves={})  # priorités seules
    time.now += 100  # rafales reconstituées
    return PriorityCallScheduler(limiter, monotonic=time.monotonic), limiter, time


def test_risk_reduction_then_reconciliation_then_entries_then_collection() -> None:
    sched, limiter, _ = scheduler()
    order: list[str] = []

    def job(name: str, category: RequestCategory) -> None:
        limiter.acquire(category)  # comme l'adaptateur : le travail consomme son budget
        order.append(name)

    info, check = RequestCategory.INFO, RequestCategory.ORDER_CHECK
    sched.submit(CallPriority.BACKGROUND, info, lambda: job("background", info))
    sched.submit(CallPriority.COLLECTION, info, lambda: job("collection", info))
    sched.submit(CallPriority.COMMAND, check, lambda: job("entry", check), command_kind=INCREASE)
    sched.submit(CallPriority.RECONCILIATION, info, lambda: job("reconciliation", info))
    sched.submit(CallPriority.COMMAND, check, lambda: job("close", check), command_kind=REDUCE)
    while sched.run_ready():
        pass
    assert order == ["close", "reconciliation", "entry", "collection", "background"]


def test_command_kind_is_declared_by_commands_only() -> None:
    sched, _, _ = scheduler()
    with pytest.raises(ValueError, match="risque"):
        sched.submit(CallPriority.COMMAND, RequestCategory.TRADE, lambda: None)
    with pytest.raises(ValueError, match="risque"):
        sched.submit(CallPriority.COLLECTION, RequestCategory.INFO, lambda: None, command_kind=REDUCE)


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
    command = sched.submit(
        CallPriority.COMMAND, RequestCategory.ORDER_CHECK, lambda: ran.append("command"), command_kind=INCREASE
    )
    sched.submit(CallPriority.COLLECTION, RequestCategory.INFO, lambda: ran.append("info"))
    assert not sched.run_ready()  # la collecte attend : la commande passe d'abord
    time.now += 2
    assert sched.run_ready()
    assert ran == ["command"] and command.done()


def test_a_distant_command_lets_other_work_proceed() -> None:
    sched, limiter, _ = scheduler()
    limiter.acquire(RequestCategory.TRADE)  # rafale TRADE (1) consommée : prochain jeton dans ~3 s
    ran: list[str] = []
    sched.submit(CallPriority.COMMAND, RequestCategory.TRADE, lambda: ran.append("trade"), command_kind=INCREASE)
    sched.submit(CallPriority.COLLECTION, RequestCategory.INFO, lambda: ran.append("info"))
    assert sched.run_ready()
    assert ran == ["info"]


def test_repeated_entries_never_starve_collection() -> None:
    """Des entrées soumises sans fin, toujours imminentes, ne retiennent la collecte que jusqu'à sa borne (30 s)."""
    sched, limiter, time = scheduler()
    for _ in range(2):
        limiter.acquire(RequestCategory.ORDER_CHECK)
    ran: list[str] = []
    sched.submit(CallPriority.COLLECTION, RequestCategory.INFO, lambda: ran.append("collection"))
    start = time.now

    def entry() -> None:
        limiter.acquire(RequestCategory.ORDER_CHECK)
        ran.append("entry")

    while "collection" not in ran:
        sched.submit(CallPriority.COMMAND, RequestCategory.ORDER_CHECK, entry, command_kind=INCREASE)
        if not sched.run_ready():
            time.now += 0.5
        assert time.now - start <= 31, "collecte privée au-delà de sa borne"
    assert ran.count("entry") >= 1


def test_starving_work_never_overtakes_risk_reduction() -> None:
    sched, limiter, time = scheduler()
    for _ in range(2):
        limiter.acquire(RequestCategory.ORDER_CHECK)
    ran: list[str] = []
    sched.submit(CallPriority.COLLECTION, RequestCategory.INFO, lambda: ran.append("collection"))
    time.now += 60  # la collecte est affamée ; une fermeture devient imminente
    for _ in range(2):
        limiter.acquire(RequestCategory.ORDER_CHECK)
    sched.submit(CallPriority.COMMAND, RequestCategory.ORDER_CHECK, lambda: ran.append("close"), command_kind=REDUCE)
    assert not sched.run_ready()  # la fermeture, imminente, retient même un travail affamé
    time.now += 2
    assert sched.run_ready() and ran == ["close"]
    assert sched.run_ready() and ran == ["close", "collection"]


def test_blocked_entries_leave_risk_reduction_untouched() -> None:
    sched, _, _ = scheduler()
    ran: list[str] = []
    pending_entry = sched.submit(
        CallPriority.COMMAND, RequestCategory.ORDER_CHECK, lambda: ran.append("entry"), command_kind=INCREASE
    )
    sched.block_entries("ANOMALY")
    assert sched.entries_blocked == "ANOMALY"
    with pytest.raises(EntriesBlockedError):
        pending_entry.result(timeout=0)
    late_entry = sched.submit(CallPriority.COMMAND, RequestCategory.TRADE, lambda: None, command_kind=INCREASE)
    with pytest.raises(EntriesBlockedError):
        late_entry.result(timeout=0)
    close = sched.submit(CallPriority.COMMAND, RequestCategory.ORDER_CHECK, lambda: "closed", command_kind=REDUCE)
    assert sched.run_ready() and close.result(timeout=0) == "closed"
    assert ran == []
    sched.unblock_entries()
    assert sched.entries_blocked is None


def position(stop: str | None, side: Side = Side.BUY) -> BrokerPosition:
    return BrokerPosition(
        ticket=9,
        identifier=9,
        symbol=FX,
        side=side,
        volume=Decimal("0.01"),
        open_price=Decimal("1.1"),
        current_price=Decimal("1.1"),
        stop_loss=Decimal(stop) if stop else None,
        take_profit=None,
        open_time_msc=1,
        magic=MAGIC,
        comment=COMMENT,
        profit=Decimal(0),
        swap=Decimal(0),
        reason_raw=3,
    )


def sltp(stop: str | None) -> BrokerRequest:
    return BrokerRequest(
        action=TradeAction.SLTP, symbol=FX, position_ticket=9, stop_loss=Decimal(stop) if stop else None
    )


def test_request_classification() -> None:
    entry = BrokerRequest(
        action=TradeAction.DEAL, symbol=FX, order_type=BrokerOrderType.BUY, volume=Decimal("0.01"), magic=MAGIC
    )
    close = BrokerRequest(
        action=TradeAction.DEAL,
        symbol=FX,
        order_type=BrokerOrderType.SELL,
        volume=Decimal("0.01"),
        position_ticket=9,
        magic=MAGIC,
    )
    cancel = BrokerRequest(action=TradeAction.REMOVE, symbol=FX, order_ticket=5)
    assert classify_request(entry) is INCREASE
    assert classify_request(close) is REDUCE
    assert classify_request(cancel) is REDUCE
    assert classify_request(sltp("1.0950"), position("1.0900")) is REDUCE  # stop resserré (achat)
    assert classify_request(sltp("1.0950"), position(None)) is REDUCE  # stop posé
    assert classify_request(sltp("1.0850"), position("1.0900")) is INCREASE  # stop élargi
    assert classify_request(sltp("1.0850"), position("1.0900", Side.SELL)) is REDUCE  # vente : plus bas = resserré
    assert classify_request(sltp("1.0950")) is INCREASE  # position inconnue : dans le doute, restreint


def test_errors_are_relayed_and_cancelled_jobs_skipped() -> None:
    sched, _, _ = scheduler()

    def boom() -> None:
        raise RuntimeError("échec")

    failing = sched.submit(CallPriority.COLLECTION, RequestCategory.INFO, boom)
    cancelled = sched.submit(CallPriority.RECONCILIATION, RequestCategory.INFO, lambda: 1)
    assert cancelled.cancel()
    assert sched.run_ready()
    with pytest.raises(RuntimeError, match="échec"):
        failing.result(timeout=0)
    assert sched.pending == 0


def test_close_cancels_pending_jobs_as_certainly_not_sent() -> None:
    sched, _, _ = scheduler()
    pending = sched.submit(CallPriority.COMMAND, RequestCategory.TRADE, lambda: "sent", command_kind=REDUCE)
    sched.close()
    with pytest.raises(SchedulerClosedError):
        pending.result(timeout=0)
    late = sched.submit(CallPriority.COMMAND, RequestCategory.TRADE, lambda: "sent", command_kind=REDUCE)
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
