"""Retrouver le numéro d'ordre d'une entrée exécutée : une preuve entière, ou rien.

Le courtier est réduit à ce qu'il rend, derrière un quota. L'écriture se prouve sur PostgreSQL
(``test_pg_missing_numbers.py``).
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.dispatch_support import entry
from tests.factories import NOW
from tests.stop_move_release_support import entry_deal, opening
from traderia.control.proof_schedule import ProofSchedule
from traderia.core.contracts import ExecutionReport, OrderCommand
from traderia.core.contracts.enums import CommandStatus, DataOrigin, Side
from traderia.core.ports import (
    BrokerDeal,
    BrokerError,
    BrokerOrder,
    BrokerOrderType,
    BrokerPosition,
    DealTypeRaw,
    FixedClock,
)
from traderia.mt5.missing_numbers import MissingNumbers, NumberSearch
from traderia.mt5.outcome_reports import OutcomeReports
from traderia.mt5.quota_patience import QuotaPatience
from traderia.mt5.reconcile import ReconcileQuery

pytestmark = pytest.mark.unit

S = CommandStatus
ORDER = 41
NO_ONE: frozenset[UUID] = frozenset()
KINDS = {Side.BUY: (BrokerOrderType.BUY, DealTypeRaw.BUY), Side.SELL: (BrokerOrderType.SELL, DealTypeRaw.SELL)}


class BaseDownError(RuntimeError):
    """La base ne répond plus."""


@dataclass(frozen=True)
class Executed:
    command: OrderCommand
    status: CommandStatus


class Broker:
    """L'historique du compte, et rien d'ouvert."""

    def __init__(self) -> None:
        self.orders: list[BrokerOrder] = []
        self.deals: list[BrokerDeal] = []
        self.failure: Exception | None = None
        self.now = 1_000.0
        self.quota_wait = 0.0  # secondes à attendre avant une lecture
        self.history_wait = 0.0  # et avant l'historique, lu après les positions
        self.patience = QuotaPatience(self.sleep)
        self.reads = 0
        self.periods: list[tuple[int, int]] = []

    def sleep(self, seconds: float) -> None:
        self.now += seconds

    def positions(self, **_: Any) -> tuple[BrokerPosition, ...]:
        self.patience(self.quota_wait)
        self.reads += 1
        return ()

    def open_orders(self, **_: Any) -> tuple[BrokerOrder, ...]:
        return ()

    def history_orders(self, start: int, end: int, **_: Any) -> tuple[BrokerOrder, ...]:
        self.patience(self.history_wait)
        self.periods.append((start, end))
        if self.failure is not None:
            raise self.failure
        return tuple(self.orders)

    def history_deals(self, start: int, end: int, **_: Any) -> tuple[BrokerDeal, ...]:
        return tuple(self.deals)

    def executed(
        self, command: OrderCommand, number: int = ORDER, *, deal: dict[str, Any] | None = None, **order: Any
    ) -> None:
        """L'ordre de cette entrée, exécuté en une transaction."""
        kind, side = KINDS[command.side]
        at = int(NOW.timestamp() * 1000)
        ordered = {
            "symbol": command.symbol,
            "order_type": kind,
            "volume_initial": command.volume_lots,
            "stop_loss": command.stop_loss,
            "comment": command.comment,
            "magic": command.magic,
            "setup_time_msc": at,
            "done_time_msc": at,
        }
        dealt = {
            "symbol": command.symbol,
            "type_raw": int(side),
            "volume": command.volume_lots,
            "time_msc": at,
            "magic": command.magic,
        }
        self.orders.append(opening(number, None, **{**ordered, **order}))
        self.deals.append(entry_deal(number, **{**dealt, **(deal or {})}))


class Store:
    def __init__(self, *entries: Executed) -> None:
        self.entries = list(entries)
        self.reports: list[ExecutionReport] = []
        self.free = True  # le numéro n'est à aucune autre entrée
        self.unwritten: dict[UUID, Exception] = {}

    def executed_without_number(self) -> list[Executed]:
        numbered = {report.command_id for report in self.reports}
        return [one for one in self.entries if one.command.command_id not in numbered]

    def attach_number(self, report: ExecutionReport) -> bool:
        if report.command_id in self.unwritten:
            raise self.unwritten[report.command_id]
        if self.free:
            self.reports.append(report)
        return self.free


def query(command: OrderCommand) -> ReconcileQuery:
    return ReconcileQuery(
        comment=command.comment,
        magic=command.magic,
        symbol=command.symbol,
        volume=command.volume_lots,
        window_start=int((NOW - timedelta(minutes=1)).timestamp()),
        window_end=int((NOW + timedelta(minutes=1)).timestamp()),
        order_type=KINDS[command.side][0],
        stop_loss=command.stop_loss,
    )


class Bench:
    def __init__(self, status: CommandStatus = S.FILLED) -> None:
        self.command = entry()
        self.store, self.broker = Store(Executed(self.command, status)), Broker()
        self.search = self.searching(query)

    def searching(self, asked: Any) -> MissingNumbers:
        reports = OutcomeReports(self, clock=FixedClock(NOW), data_origin=DataOrigin.SIMULATED)
        return MissingNumbers(
            self.store,
            self.broker,
            query=asked,
            reports=reports,
            schedule=ProofSchedule(lambda: self.broker.now),
            brief=self.broker.patience.brief,
            unwritten=(BaseDownError,),
        )

    def add(self) -> OrderCommand:
        """Une autre entrée sans numéro."""
        command = entry()
        self.store.entries.append(Executed(command, S.FILLED))
        return command

    def move_entry(self, *_: object) -> bool:
        raise AssertionError("l'issue est déjà écrite : elle ne change pas")

    def nothing_found(self) -> bool:
        return self.search.run().left == {self.command.command_id} and self.store.reports == []

    def read_times(self, seconds: float) -> list[float]:
        """Quand le courtier est lu, depuis maintenant, à raison d'un passage toutes les deux secondes."""
        begun = self.broker.now
        found = []
        while self.broker.now - begun < seconds:
            before = self.broker.reads
            self.search.run()
            if self.broker.reads > before:
                found.append(self.broker.now - begun)
            self.broker.now += 2
        return found


@pytest.fixture
def bench() -> Bench:
    return Bench()


def test_a_whole_proof_writes_the_number(bench: Bench) -> None:
    bench.broker.executed(bench.command)
    with capture_logs() as logs:
        assert bench.search.run() == NumberSearch(left=NO_ONE, whole=True)
    [report] = bench.store.reports
    assert (report.command_id, report.order_ticket, report.status) == (bench.command.command_id, ORDER, S.FILLED)
    assert [(log["event"], log["log_level"]) for log in logs] == [("missing_numbers.found", "warning")]


def test_nothing_missing_reads_no_broker(bench: Bench) -> None:
    bench.store.entries = []
    assert bench.search.run() == NumberSearch(left=NO_ONE, whole=True) and bench.broker.reads == 0


def test_a_comment_cut_by_the_broker_is_still_ours(bench: Bench) -> None:
    bench.broker.executed(bench.command, comment=bench.command.comment[:16])
    assert bench.search.run().left == NO_ONE and len(bench.store.reports) == 1


@pytest.mark.parametrize(
    ("order", "deal"),
    [
        ({"comment": ""}, {}),
        ({"stop_loss": Decimal("1")}, {}),
        ({"stop_loss": None}, {}),
        ({"volume_initial": Decimal("9")}, {}),
        ({"symbol": "AUTRE"}, {}),
        ({}, {"position_ticket": 77}),
        ({}, {"position_ticket": None}),
    ],
    ids=[
        "commentaire-efface",
        "autre-stop",
        "sans-stop",
        "autre-volume",
        "autre-symbole",
        "autre-position",
        "sans-position",
    ],
)
def test_a_partial_proof_writes_nothing(bench: Bench, order: dict[str, Any], deal: dict[str, Any]) -> None:
    bench.broker.executed(bench.command, deal=deal, **order)
    assert bench.nothing_found()


@pytest.mark.parametrize("late", ["ordre", "tout"])
def test_a_late_history_is_read_again_after_ten_seconds(bench: Bench, late: str) -> None:
    broker = bench.broker
    broker.executed(bench.command, deal={"comment": bench.command.comment})
    orders, deals = broker.orders, broker.deals
    broker.orders, broker.deals = [], [] if late == "tout" else deals
    assert bench.read_times(6) == [0] and bench.store.reports == []
    broker.orders, broker.deals = orders, deals
    assert bench.read_times(6) == [4] and len(bench.store.reports) == 1


def test_a_whole_reading_that_proves_nothing_waits_a_minute(bench: Bench) -> None:
    bench.broker.executed(bench.command, stop_loss=None)
    assert bench.read_times(100) == [0, 60]


def test_a_broker_that_does_not_answer_is_asked_less_and_less(bench: Bench) -> None:
    bench.broker.failure = BrokerError("historique illisible")
    assert bench.read_times(200) == [0, 10, 30, 70, 130, 190]


def test_a_new_entry_never_waits(bench: Bench) -> None:
    bench.broker.failure = BrokerError("historique illisible")
    assert bench.read_times(2) == [0]
    bench.add()
    assert bench.read_times(2) == [0]


def test_two_possible_orders_name_none(bench: Bench) -> None:
    bench.broker.executed(bench.command)
    bench.broker.executed(bench.command, ORDER + 1)
    assert bench.nothing_found()


def test_a_number_already_attached_to_another_entry_is_never_written(bench: Bench) -> None:
    bench.broker.executed(bench.command)
    bench.store.free = False
    assert bench.nothing_found()


def test_a_broker_that_contradicts_the_written_outcome_is_a_doubt() -> None:
    bench = Bench(S.PARTIALLY_FILLED)
    bench.broker.executed(bench.command)
    assert bench.nothing_found()


def test_an_accepted_order_may_have_been_executed_since() -> None:
    bench = Bench(S.SENT)
    bench.broker.executed(bench.command)
    assert bench.search.run().left == NO_ONE


@pytest.mark.parametrize("missing", [{"order_type": None}, {"stop_loss": None}, None], ids=["sens", "stop", "tout"])
def test_a_question_that_does_not_compare_everything_is_never_asked(
    bench: Bench, missing: dict[str, Any] | None
) -> None:
    bench.broker.executed(bench.command)
    bench.search = bench.searching(lambda one: None if missing is None else replace(query(one), **missing))
    assert bench.nothing_found() and bench.broker.reads == 0


# --- ni le quota, ni une panne ne retiennent ou ne cachent rien -------------------------------------------------------


def test_a_busy_quota_hands_back_at_once_and_stays_due(bench: Bench) -> None:
    bench.broker.executed(bench.command)
    bench.broker.quota_wait = 45
    at = bench.broker.now
    for _ in range(3):
        assert bench.search.run() == NumberSearch(left=frozenset({bench.command.command_id}), whole=False)
    assert (bench.broker.now, bench.broker.reads) == (at, 0)
    bench.broker.quota_wait = 0
    assert bench.search.run().left == NO_ONE and bench.broker.now == at


def test_a_search_begun_then_refused_waits_before_it_is_paid_again(bench: Bench) -> None:
    """Sans attente, l'historique occupé coûterait deux lectures du compte à chaque passage."""
    bench.broker.executed(bench.command)
    bench.broker.history_wait = 45
    for _ in range(10):
        assert not bench.search.run().whole
    assert bench.broker.reads == 1
    assert bench.read_times(40) == [10, 30]
    bench.broker.history_wait = 0
    bench.broker.now += 60
    assert bench.search.run().left == NO_ONE


def test_an_unreadable_broker_still_names_the_entries_left(bench: Bench) -> None:
    bench.broker.failure = BrokerError("historique illisible")
    with capture_logs() as logs:
        for _ in range(3):
            assert bench.search.run() == NumberSearch(left=frozenset({bench.command.command_id}), whole=False)
    told = [log for log in logs if log["event"] == "missing_numbers.not_found"]
    assert [(log["command_ids"], log["broker_read"]) for log in told] == [([str(bench.command.command_id)], False)]


def test_the_alert_is_said_again_once_the_broker_has_been_read(bench: Bench) -> None:
    """« Pas lu » puis « lu, et introuvable » : deux choses différentes pour qui reçoit l'alerte."""
    bench.broker.failure = BrokerError("historique illisible")
    with capture_logs() as logs:
        bench.read_times(6)
        bench.broker.failure = None
        bench.read_times(200)
    told = [log["broker_read"] for log in logs if log["event"] == "missing_numbers.not_found"]
    assert told == [False, True]


def test_an_entry_that_cannot_be_written_hides_no_other(bench: Bench) -> None:
    second = bench.add()
    bench.broker.executed(bench.command)
    bench.broker.executed(second, ORDER + 1)
    bench.store.unwritten[bench.command.command_id] = BaseDownError()
    assert bench.search.run() == NumberSearch(left=frozenset({bench.command.command_id}), whole=False)
    assert [report.command_id for report in bench.store.reports] == [second.command_id]
    bench.store.unwritten.clear()
    assert bench.search.run() == NumberSearch(left=NO_ONE, whole=True)  # une entrée de moins : question neuve


def test_a_defect_is_never_hidden(bench: Bench) -> None:
    bench.broker.executed(bench.command)
    bench.store.unwritten[bench.command.command_id] = KeyError("défaut")
    with pytest.raises(KeyError):
        bench.search.run()


def test_one_reading_serves_every_entry(bench: Bench) -> None:
    """Une période qui les couvre toutes, et chaque numéro à son entrée."""
    second = bench.add()
    bench.broker.executed(bench.command)
    bench.broker.executed(second, ORDER + 1)
    hour = 3600
    first = query(bench.command)
    earlier = replace(query(second), window_start=first.window_start - hour)
    bench.search = bench.searching(lambda one: first if one is bench.command else earlier)
    assert bench.search.run().left == NO_ONE
    assert bench.broker.periods == [(earlier.window_start, first.window_end)] and bench.broker.reads == 1
    assert {report.command_id: report.order_ticket for report in bench.store.reports} == {
        bench.command.command_id: ORDER,
        second.command_id: ORDER + 1,
    }


def test_the_order_of_another_program_is_not_ours(bench: Bench) -> None:
    bench.broker.executed(bench.command, magic=bench.command.magic + 1)
    assert bench.nothing_found()


def test_a_missing_number_is_told_once(bench: Bench) -> None:
    with capture_logs() as logs:
        for _ in range(3):
            assert bench.nothing_found()
        bench.add()
        assert len(bench.search.run().left) == 2
    assert [(log["event"], len(log["command_ids"])) for log in logs] == [
        ("missing_numbers.not_found", 1),
        ("missing_numbers.not_found", 2),
    ]
