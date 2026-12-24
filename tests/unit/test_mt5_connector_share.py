"""Part du connecteur et réserve des sorties branchées (D4 (i), V25 ; amendement de l'ADR 0024, accordé le 15/12).

Le connecteur tient sa part fixe par compte (9 requêtes de trading par minute), sorties comprises ; dans cette part,
les demandes ordinaires s'arrêtent à 3 et laissent 6 requêtes aux sorties. Seul un REMOVE, ou un DEAL qui ferme ou
réduit la position désignée, est une sortie (``is_exit_request``) ; tout le reste, et tout cas que le contrôle ne peut
établir, est ordinaire. Les conditions de Principal (13:17Z) sont prouvées ici, une par section."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from tests.fake_broker_support import COMMENT, FX, LOGIN, MAGIC, PASSWORD, SERVER, close, make_broker, market, quote
from tests.mt5_simulator import SimulatedMt5
from tests.mt5_support import FakeTime, build_service, demo_config, fresh_lease_for_tests, policy
from traderia.core.contracts.enums import RequestCategory as Q
from traderia.core.contracts.enums import Side
from traderia.core.ports import BrokerOrderType, BrokerPosition, BrokerRequest, TradeAction
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.rate_limit import (
    BudgetScope,
    ExitReserve,
    MemoryBudgetJournal,
    MemorySharedBudget,
    RateLimiter,
    is_exit_request,
)
from traderia.mt5.scheduler import CallPriority, CommandKind, PriorityCallScheduler, classify_request
from traderia.storage.db.budget import ceiling_rows

pytestmark = pytest.mark.unit

CONNECTOR = 9
RESERVE = 6
ORDINARY = 3
TRADE_TOKEN_SECONDS = 1 / 0.33 + 0.01  # une requête de trading au débit moyen, rafale de 1
WALL = datetime(2027, 3, 10, 9, 0, tzinfo=UTC)
SCOPE = BudgetScope("vps-1", "terminal-a", "xm-demo-a")


def position(
    *, ticket: int = 7, side: Side = Side.BUY, volume: str = "0.10", stop: str | None = "1.09"
) -> BrokerPosition:
    return BrokerPosition(
        ticket=ticket,
        identifier=ticket,
        symbol=FX,
        side=side,
        volume=Decimal(volume),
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


def remove(order_ticket: int) -> BrokerRequest:
    return BrokerRequest(action=TradeAction.REMOVE, symbol=FX, order_ticket=order_ticket)


def sltp(stop: str, *, ticket: int = 7) -> BrokerRequest:
    return BrokerRequest(action=TradeAction.SLTP, symbol=FX, position_ticket=ticket, stop_loss=Decimal(stop))


def pending(price: str = "1.09500") -> BrokerRequest:
    return BrokerRequest(
        action=TradeAction.PENDING,
        symbol=FX,
        order_type=BrokerOrderType.BUY_LIMIT,
        volume=Decimal("0.01"),
        price=Decimal(price),
        stop_loss=Decimal("1.08000"),
        magic=MAGIC,
        comment=COMMENT,
    )


class Clocks:
    """Temps monotone simulé et horloge murale qui le suit (journal des budgets)."""

    def __init__(self) -> None:
        self.time = FakeTime()
        self.start = self.time.now

    def wall(self) -> datetime:
        return WALL + timedelta(seconds=self.time.now - self.start)


def journaled(
    clocks: Clocks | None = None, journal: MemoryBudgetJournal | None = None
) -> tuple[RateLimiter, Clocks, MemoryBudgetJournal]:
    clocks = clocks or Clocks()
    journal = journal if journal is not None else MemoryBudgetJournal()
    limiter = RateLimiter(
        policy(), monotonic=clocks.time.monotonic, sleep=clocks.time.sleep, journal=journal, wall_clock=clocks.wall
    )
    return limiter, clocks, journal


def busiest_minute(instants: Sequence[datetime]) -> int:
    ordered = sorted(instants)
    return max((sum(1 for t in ordered if start <= t < start + timedelta(minutes=1)) for start in ordered), default=0)


def times(journal: MemoryBudgetJournal, key: str) -> list[datetime]:
    return [entry.at_utc for entry in journal.entries if entry.key == key]


def exhaust_ordinary(limiter: RateLimiter, category: Q = Q.TRADE, count: int = ORDINARY) -> None:
    for _ in range(count):
        limiter.acquire(category)
    assert limiter.wait_seconds(category) > 30.0  # la part ordinaire de la minute est prise


# ---------------------------------------------------------------------------------------- politique, D4


def test_the_policy_gives_the_connector_9_of_which_6_are_kept_for_exits() -> None:
    limits = policy()
    assert limits.connector_per_minute(Q.TRADE) == CONNECTOR
    assert limits.exit_reserves[Q.TRADE].per_minute == RESERVE
    assert limits.ordinary_per_minute(Q.TRADE) == ORDINARY
    assert (limits.connector_per_minute(Q.INFO), limits.ordinary_per_minute(Q.INFO)) == (199, 118)


# ------------------------------------------------------- condition 1 : qui a droit à la réserve, et rien d'autre


@pytest.mark.parametrize(
    ("request_", "held", "expected"),
    [
        (remove(41), None, True),  # annulation d'un ordre en attente
        (close(7, BrokerOrderType.SELL, "0.10"), position(), True),  # fermeture totale
        (close(7, BrokerOrderType.SELL, "0.04"), position(), True),  # réduction
        (close(7, BrokerOrderType.BUY, "0.10", sl=None), position(side=Side.SELL), True),  # fermeture d'une vente
        (close(7, BrokerOrderType.SELL, "0.11"), position(), False),  # plus que la position : retournement
        (close(7, BrokerOrderType.BUY, "0.05"), position(), False),  # même sens : augmentation d'exposition
        (close(7, BrokerOrderType.SELL, "0.10"), None, False),  # position inconnue du contrôle
        (close(7, BrokerOrderType.SELL, "0.10"), position(ticket=8), False),  # une autre position
        (close(7, BrokerOrderType.SELL, "0.10", symbol="EURUSD#"), position(), False),  # un autre symbole
        (market(BrokerOrderType.SELL, "0.10"), position(), False),  # ouverture, même opposée à la position tenue
        (market(BrokerOrderType.BUY, "0.10"), None, False),  # ouverture
        (pending(), None, False),  # ordre en attente
        (sltp("1.095"), position(), False),  # stop resserré : ordinaire pour le quota (condition 4)
        (sltp("1.095"), None, False),
    ],
)
def test_only_a_remove_or_a_deal_that_closes_or_reduces_the_named_position_is_an_exit(
    request_: BrokerRequest, held: BrokerPosition | None, expected: bool
) -> None:
    assert is_exit_request(request_, held) is expected


def test_an_opening_never_takes_the_reserve_even_when_the_caller_names_a_position() -> None:
    limiter, _, _ = journaled()
    exhaust_ordinary(limiter)
    for request_ in (market(BrokerOrderType.SELL, "0.10"), close(7, BrokerOrderType.BUY, "0.05")):
        assert not is_exit_request(request_, position())
        assert limiter.wait_seconds(Q.TRADE, for_exit=is_exit_request(request_, position())) > 30.0


# ------------------------------------------------------ condition 2 : les sorties gardent leur capacité


def test_exits_still_pass_when_the_ordinary_share_is_spent() -> None:
    limiter, clocks, journal = journaled()
    exhaust_ordinary(limiter)
    first = clocks.time.now
    for _ in range(RESERVE):
        assert limiter.acquire(Q.TRADE, for_exit=True) <= TRADE_TOKEN_SECONDS
    assert clocks.time.now - first < 60.0  # les six sorties passent dans la minute des entrées
    assert limiter.wait_seconds(Q.TRADE) > 0.0  # la part ordinaire, elle, attend toujours
    assert len(times(journal, "account:TRADE:connector")) == CONNECTOR


def test_the_readings_an_exit_needs_pass_when_ordinary_readings_are_spent() -> None:
    limiter, clocks, _ = journaled()
    clocks.time.now += 100
    while limiter.wait_seconds(Q.INFO) == 0.0:
        limiter.acquire(Q.INFO)
    assert limiter.wait_seconds(Q.INFO) > 0.0
    assert limiter.wait_seconds(Q.INFO, for_exit=True) == 0.0  # deux jetons de rafale gardés aux sorties


def ready_adapter() -> tuple[Mt5Broker, FakeBroker, FakeTime, RateLimiter]:
    broker = make_broker(connect=False)
    time = FakeTime()
    limiter = RateLimiter(policy(), monotonic=time.monotonic, sleep=time.sleep)
    adapter = Mt5Broker(
        SimulatedMt5(broker),
        demo_config(),
        limiter,
        trading_enabled=True,
        monotonic=time.monotonic,
        lease=fresh_lease_for_tests(time.monotonic),
    )
    adapter.connect(LOGIN, SERVER, PASSWORD)
    quote(broker, "1.10000", "1.10010")
    return adapter, broker, time, limiter


def waited(time: FakeTime, action: object) -> float:
    before = len(time.sleeps)
    if callable(action):
        action()
    return sum(time.sleeps[before:])


def test_the_emergency_stop_closes_every_position_and_cancels_every_order_once_entries_are_spent() -> None:
    adapter, broker, time, limiter = ready_adapter()
    adapter.prepare_send(market(BrokerOrderType.BUY, "0.02", sl="1.09000"))()
    adapter.prepare_send(market(BrokerOrderType.SELL, "0.01", sl="1.11000"))()
    adapter.prepare_send(pending())()
    assert limiter.wait_seconds(Q.TRADE) > 30.0  # trois entrées : la part ordinaire de la minute est prise
    start = time.now
    for order in broker.open_orders():
        assert waited(time, lambda o=order: adapter.prepare_send(remove(o.ticket))()) <= TRADE_TOKEN_SECONDS
    for held in broker.positions():
        side = BrokerOrderType.SELL if held.side is Side.BUY else BrokerOrderType.BUY
        request_ = close(held.ticket, side, str(held.volume))
        assert waited(time, lambda r=request_, h=held: adapter.prepare_send(r, closing=h)()) <= TRADE_TOKEN_SECONDS
    assert broker.positions() == () and broker.open_orders() == ()
    assert time.now - start < 30.0


def test_a_close_without_the_position_waits_like_an_entry() -> None:
    adapter, broker, time, _ = ready_adapter()
    adapter.prepare_send(market(BrokerOrderType.BUY, "0.02", sl="1.09000"))()
    adapter.prepare_send(pending())()
    adapter.prepare_send(pending("1.09400"))()
    (held,) = broker.positions()
    request_ = close(held.ticket, BrokerOrderType.SELL, "0.02")
    assert waited(time, lambda: adapter.prepare_send(request_)) > 30.0  # le contrôle n'a rien établi : ordinaire


# -------------------------------------------- condition 3 : la part du connecteur borne tout, sorties comprises


def test_exits_alone_never_exceed_the_connector_share() -> None:
    limiter, clocks, journal = journaled()
    end = clocks.time.now + 180
    while clocks.time.now < end:
        limiter.acquire(Q.TRADE, for_exit=True)
    assert busiest_minute(times(journal, "account:TRADE")) == CONNECTOR


def test_exits_and_entries_together_never_exceed_the_connector_share() -> None:
    limiter, clocks, journal = journaled()
    end = clocks.time.now + 180
    turn = 0
    while clocks.time.now < end:
        for_exit = turn % 2 == 1
        if limiter.wait_seconds(Q.TRADE, for_exit=for_exit) == 0.0:
            limiter.acquire(Q.TRADE, for_exit=for_exit)
        else:
            clocks.time.sleep(0.25)
        turn += 1
    assert busiest_minute(times(journal, "account:TRADE")) <= CONNECTOR
    assert busiest_minute(times(journal, "account:TRADE:ordinary")) <= ORDINARY


def test_a_restart_keeps_the_connector_share_spent() -> None:
    limiter, clocks, journal = journaled()
    for _ in range(CONNECTOR):
        limiter.acquire(Q.TRADE, for_exit=True)
    clocks.time.now += 1
    restarted, _, _ = journaled(clocks, journal)
    assert restarted.wait_seconds(Q.TRADE, for_exit=True) > 20.0


def test_a_reserve_as_large_as_the_connector_share_is_refused() -> None:
    time = FakeTime()
    with pytest.raises(ValueError, match="réserve"):
        RateLimiter(
            policy(),
            monotonic=time.monotonic,
            sleep=time.sleep,
            exit_reserves={Q.TRADE: ExitReserve(burst=0, per_minute=CONNECTOR)},
        )


def test_without_a_reserve_the_connector_share_still_applies() -> None:
    clocks, journal = Clocks(), MemoryBudgetJournal()
    limiter = RateLimiter(
        policy(),
        monotonic=clocks.time.monotonic,
        sleep=clocks.time.sleep,
        journal=journal,
        wall_clock=clocks.wall,
        exit_reserves={},
    )
    end = clocks.time.now + 120
    while clocks.time.now < end:
        limiter.acquire(Q.TRADE)
    assert busiest_minute(times(journal, "account:TRADE")) == CONNECTOR


def test_the_policy_reserve_applies_when_none_is_given() -> None:
    limiter, clocks, journal = journaled()
    end = clocks.time.now + 120
    while clocks.time.now < end:
        limiter.acquire(Q.TRADE)
    assert busiest_minute(times(journal, "account:TRADE")) == ORDINARY


# ------------------------------------- condition 4 : stop resserré, ordinaire pour le quota, prioritaire au rang


def test_a_tightened_stop_reduces_the_risk_but_takes_the_ordinary_share() -> None:
    held = position()
    request_ = sltp("1.095")
    assert classify_request(request_, held) is CommandKind.RISK_REDUCING
    assert not is_exit_request(request_, held)


def test_the_scheduler_runs_an_exit_while_a_tightened_stop_waits() -> None:
    time = FakeTime()
    limiter = RateLimiter(policy(), monotonic=time.monotonic, sleep=time.sleep)
    time.now += 100
    exhaust_ordinary(limiter)
    time.now += TRADE_TOKEN_SECONDS
    sched = PriorityCallScheduler(limiter, monotonic=time.monotonic)
    ran: list[str] = []
    reduce = CommandKind.RISK_REDUCING
    sched.submit(CallPriority.COMMAND, Q.TRADE, lambda: ran.append("stop"), command_kind=reduce)
    sched.submit(CallPriority.COMMAND, Q.TRADE, lambda: ran.append("close"), command_kind=reduce, for_exit=True)
    while sched.run_ready():
        pass
    assert ran == ["close"]
    assert sched.pending == 1


def test_only_a_risk_reducing_command_may_declare_an_exit() -> None:
    time = FakeTime()
    sched = PriorityCallScheduler(RateLimiter(policy(), monotonic=time.monotonic, sleep=time.sleep))
    with pytest.raises(ValueError, match="sortie"):
        sched.submit(
            CallPriority.COMMAND, Q.TRADE, lambda: None, command_kind=CommandKind.RISK_INCREASING, for_exit=True
        )
    with pytest.raises(ValueError, match="sortie"):
        sched.submit(CallPriority.RECONCILIATION, Q.INFO, lambda: None, for_exit=True)


# --------------------------------------------- budget partagé : chaque clé réservée a son plafond en base


class SpyShared(MemorySharedBudget):
    def __init__(self) -> None:
        super().__init__()
        self.ceilings: list[dict[str, int]] = []

    def reserve(self, ceilings: Mapping[str, int], at_utc: datetime) -> float:
        self.ceilings.append(dict(ceilings))
        return super().reserve(ceilings, at_utc)


def test_the_shared_budget_holds_the_connector_share_for_every_request_and_the_ordinary_share_for_entries() -> None:
    clocks = Clocks()
    shared = SpyShared()
    limiter = RateLimiter(
        policy(),
        monotonic=clocks.time.monotonic,
        sleep=clocks.time.sleep,
        wall_clock=clocks.wall,
        shared=shared,
        scope=SCOPE,
    )
    limiter.acquire(Q.TRADE)
    limiter.acquire(Q.TRADE, for_exit=True)
    entry, exit_ = shared.ceilings
    assert entry["account:xm-demo-a:TRADE:connector"] == exit_["account:xm-demo-a:TRADE:connector"] == CONNECTOR
    assert entry["account:xm-demo-a:TRADE:ordinary"] == ORDINARY
    assert "account:xm-demo-a:TRADE:ordinary" not in exit_
    rows = ceiling_rows(policy(), vps_refs=["vps-1"], terminal_refs=["terminal-a"], account_refs=["xm-demo-a"])
    for category in Q:
        for for_exit in (False, True):
            limiter.acquire(category, "EURUSD" if category is Q.PRICE_POLL else None, for_exit=for_exit)
    for ceilings in shared.ceilings:
        for key, ceiling in ceilings.items():
            assert rows[key][0] == ceiling, key  # sans ligne de plafond, la base refuserait la requête


def test_the_connector_service_hands_the_exit_flag_to_the_scheduler() -> None:
    service, *_ = build_service(EnvironmentKind.SIMULATION)
    service.start(connect_timeout_seconds=0)
    try:
        with pytest.raises(ValueError, match="sortie"):
            service.command(Q.TRADE, CommandKind.RISK_INCREASING, lambda b: None, for_exit=True)
        assert service.command(Q.INFO, CommandKind.RISK_REDUCING, lambda b: 1, for_exit=True).result(5) == 1
    finally:
        service.stop()
