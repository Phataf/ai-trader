"""Fermer une position du programme restée sans stop (``control_service.stop_exits``) : le branchement au carnet.

La règle elle-même est dans ``test_control_unprotected.py``."""

from __future__ import annotations

from collections.abc import MutableMapping
from decimal import Decimal
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW
from tests.fake_broker_support import FX, make_broker, quote
from traderia.control.exit_book import ExitEvent, ExitOpened, ExitStoreError, MemoryExitDutyStore, ReasonAdded
from traderia.control.unprotected import EntryRecord, StopReading
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.repeated_alerts import REPEAT
from traderia.control_service.stop_exits import StopExits
from traderia.core.contracts.enums import CommandStatus, ManagementReason, Side
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit

A = "xm-demo-a"
MAGIC = 7001
R = ManagementReason
PASS = 2.0  # secondes entre deux lectures
EXPLAINED = [EntryRecord(symbol=FX, side=Side.BUY, status=CommandStatus.FILLED)]
"""Une entrée exécutée dont le numéro s'est perdu : elle a pu ouvrir la position."""


class Journal(MemoryExitDutyStore):
    def __init__(self) -> None:
        super().__init__()
        self.broken = False

    def append(self, event: ExitEvent) -> int:
        if self.broken:
            raise ExitStoreError("coupure")
        return super().append(event)


class Bench:
    def __init__(self) -> None:
        self.clock = FixedClock(NOW)
        self.broker = make_broker()
        quote(self.broker, "1.10000", "1.10010")
        self.store = Journal()
        self.recovery = ExitRecovery(self.store, self.clock, accounts=frozenset({A}))
        assert self.recovery.rebuild()
        self.now = 1000.0
        self.exits = StopExits(self.recovery, account_ref=A, magic=MAGIC, monotonic=lambda: self.now)
        self.closed: set[int] = set()
        self.entries: list[EntryRecord] = EXPLAINED

    def open(self, *, stop: str | None = None, magic: int = MAGIC) -> int:
        level = None if stop is None else Decimal(stop)
        return self.broker.inject_position(FX, Side.BUY, Decimal("0.05"), stop_loss=level, magic=magic)

    def decide(self) -> bool:
        self.now += PASS
        held = tuple(one for one in self.broker.positions() if one.ticket not in self.closed)
        return self.exits.decide(StopReading.take(lambda: self.entries, lambda: held, lambda: self.now))

    def events(self) -> list[type[ExitEvent]]:
        return [type(event) for event in self.store.events()]


@pytest.fixture
def bench() -> Bench:
    return Bench()


def said(logs: list[MutableMapping[str, Any]], name: str) -> list[list[int]]:
    return [entry["position_tickets"] for entry in logs if entry["event"] == name]


def test_the_close_is_written_once_and_said_once(bench: Bench) -> None:
    ticket = bench.open()
    with capture_logs() as logs:
        for _ in range(5):
            assert bench.decide() is True
    assert bench.recovery.book is not None
    assert bench.recovery.book.reasons(A, ticket) == (R.MISSING_STOP,)
    assert bench.events() == [ExitOpened]
    assert said(logs, "stop_exits.missing") == [[ticket]] and said(logs, "stop_exits.closing") == [[ticket]]


def test_a_position_already_due_for_another_reason_takes_this_one_too(bench: Bench) -> None:
    ticket = bench.open()
    bench.recovery.exit_decided(A, ticket, R.HOLDING_RULE)
    bench.decide()
    bench.decide()
    assert bench.events() == [ExitOpened, ReasonAdded]


def test_a_close_the_book_did_not_keep_is_a_failure_and_is_written_again(bench: Bench) -> None:
    ticket = bench.open()
    bench.decide()
    bench.store.broken = True
    assert bench.decide() is False
    bench.store.broken = False
    assert bench.decide() is True
    assert bench.recovery.book is not None and bench.recovery.book.reasons(A, ticket) == (R.MISSING_STOP,)


def test_a_foreign_position_is_said_and_never_written(bench: Bench) -> None:
    ticket = bench.open(magic=0)
    with capture_logs() as logs:
        for _ in range(3):
            assert bench.decide() is True  # un doute, pas un échec
    assert said(logs, "stop_exits.foreign_missing") == [[ticket]]
    assert bench.events() == [] and bench.exits.faulty


def test_a_position_no_entry_explains_is_said_and_never_written(bench: Bench) -> None:
    ticket = bench.open()
    bench.entries = []
    with capture_logs() as logs:
        for _ in range(3):
            assert bench.decide() is True
    assert said(logs, "stop_exits.unexplained") == [[ticket]]
    assert bench.events() == [] and bench.exits.faulty


def test_the_entries_wait_for_a_first_reading_then_for_every_stop(bench: Bench) -> None:
    assert bench.exits.faulty
    bench.open(stop="1.0900")
    bench.decide()
    assert not bench.exits.faulty
    bare = bench.open()
    bench.decide()
    assert bench.exits.faulty
    bench.closed.add(bare)
    bench.decide()
    assert not bench.exits.faulty


def test_a_fault_is_said_again_every_five_minutes_as_long_as_it_lasts(bench: Bench) -> None:
    ticket = bench.open(magic=0)
    with capture_logs() as logs:
        for _ in range(int(REPEAT.total_seconds() / PASS)):
            bench.decide()
        assert said(logs, "stop_exits.foreign_missing") == [[ticket]]
        bench.decide()
    assert said(logs, "stop_exits.foreign_missing") == [[ticket], [ticket]]
    assert {entry["log_level"] for entry in logs} == {"critical"}


def test_its_end_is_said_once_with_its_ticket_and_a_new_one_is_said_at_once(bench: Bench) -> None:
    with capture_logs() as logs:
        first = bench.open(magic=0)
        bench.decide()
        bench.closed.add(first)
        bench.decide()
        bench.decide()
        second = bench.open(magic=0)
        bench.decide()
    assert [(entry["event"], entry["position_tickets"]) for entry in logs] == [
        ("stop_exits.foreign_missing", [first]),
        ("stop_exits.cleared", [first]),
        ("stop_exits.foreign_missing", [second]),
    ]


def test_a_new_ticket_or_another_fault_is_not_an_end(bench: Bench) -> None:
    ticket = bench.open()
    bench.entries = []
    with capture_logs() as logs:
        bench.decide()
        renumbered = bench.broker.change_ticket(ticket)
        bench.decide()
        bench.entries = EXPLAINED
        bench.decide()
    assert said(logs, "stop_exits.unexplained") == [[ticket], [renumbered]]
    assert said(logs, "stop_exits.missing") == [[renumbered]]
    assert said(logs, "stop_exits.cleared") == []
