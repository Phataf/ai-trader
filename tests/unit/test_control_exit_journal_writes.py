"""Exit journal writes: uncertain outcome, per-account lock, continuity on replay (1.7.3, S4/S5, plan v1.2 U5-U8).

- **Uncertain outcome** (U5): a write may land and still raise (connection lost during the commit). Each event carries
  an ``event_id`` fixed when it is made; the recovery keeps the unconfirmed event and writes it again **as it is**, so
  a retry never makes a second event. Until it is confirmed, the exit stays due and is never reported free.
- **Per-account lock** (U6, U7): a positions reading that ends an exit and an entry pass on the same account do not
  interleave; two readings of the same account write one ending. Another account is not held up. The lock bounds
  nothing in time: it only orders the work of one account.
- **Continuity** (U8): numbers read back are 1, 2, 3… with no hole and no duplicate. A hole, a duplicate, or a store
  that reports a damaged journal (truncated tail, account column unlike its event) keeps ``REBUILDING``: critical log,
  no answer for entries.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import timedelta
from uuid import uuid4

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW
from traderia.control.absence import PositionsSnapshot
from traderia.control.exit_book import (
    ExitDone,
    ExitEvent,
    ExitOpened,
    ExitStoreError,
    MemoryExitDutyStore,
    ReasonAdded,
)
from traderia.control_service.exit_recovery import ExitRecovery, RecoveryPhase
from traderia.core.contracts.enums import ManagementReason
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit

A = "xm-demo-a"
B = "xm-demo-b"
AT = NOW + timedelta(seconds=30)


def snap(*present: int, account: str = A, wall: float = 1) -> PositionsSnapshot:
    return PositionsSnapshot(
        account_ref=account,
        reading_id=uuid4(),
        at=NOW + timedelta(seconds=wall),
        monotonic=500 + wall,
        tickets=frozenset(present),
    )


def opened(ticket: int = 7, account: str = A) -> ExitOpened:
    return ExitOpened(account_ref=account, position_ticket=ticket, reason=ManagementReason.MISSING_STOP, at=NOW)


def endings(store: MemoryExitDutyStore) -> list[ExitEvent]:
    return [e for e in store.events() if isinstance(e, ExitDone)]


# --- U5: uncertain outcome --------------------------------------------------------------------------------------------


class LandsThenRaises(MemoryExitDutyStore):
    """Writes the first event of the given kind, then raises as if the commit's answer were lost."""

    def __init__(self, kind: type) -> None:
        super().__init__()
        self.kind = kind
        self.attempts: list[ExitEvent] = []
        self._failed = False

    def append(self, event: ExitEvent) -> int:
        number = super().append(event)
        if isinstance(event, self.kind):
            self.attempts.append(event)
            if not self._failed:
                self._failed = True
                raise ExitStoreError("issue inconnue")
        return number


def test_an_opening_with_an_uncertain_outcome_is_written_again_as_it_is() -> None:
    store = LandsThenRaises(ExitOpened)
    rec = ExitRecovery(store, FixedClock(AT), accounts=frozenset({A}))
    assert rec.rebuild()
    assert rec.positions_read(A, snap(7)) is True
    rec.exit_decided(A, 7, ManagementReason.MISSING_STOP)
    due = rec.exits_due(A, as_of=AT)
    assert due is None or 7 in due.position_tickets, "an unconfirmed opening is never reported free"
    rec.exit_decided(A, 7, ManagementReason.MISSING_STOP)
    first, again = store.attempts
    assert again == first and again.event_id == first.event_id
    assert store.events() == (first,)
    assert rec.book is not None and [d.position_ticket for d in rec.book.open_duties(A)] == [7]


def test_an_early_opening_with_an_uncertain_outcome_is_written_again_as_it_is() -> None:
    store = LandsThenRaises(ExitOpened)
    rec = ExitRecovery(store, FixedClock(AT), accounts=frozenset({A}))
    rec.exit_decided(A, 7, ManagementReason.MISSING_STOP)
    rec.exit_decided(A, 7, ManagementReason.MISSING_STOP)
    first, again = store.attempts
    assert again == first
    assert rec.rebuild()
    assert store.events() == (first,)
    assert rec.book is not None and [d.position_ticket for d in rec.book.open_duties(A)] == [7]


def test_an_ending_with_an_uncertain_outcome_is_written_again_and_the_exit_stays_due_until_then() -> None:
    store = LandsThenRaises(ExitDone)
    store.append(opened())
    rec = ExitRecovery(store, FixedClock(AT), accounts=frozenset({A}))
    assert rec.rebuild()
    assert rec.positions_read(A, snap(wall=1)) is True
    with pytest.raises(ExitStoreError):
        rec.positions_read(A, snap(wall=12))
    assert rec.book is not None and [d.position_ticket for d in rec.book.open_duties(A)] == [7]
    due = rec.exits_due(A, as_of=AT)
    assert due is not None and 7 in due.position_tickets
    assert rec.positions_read(A, snap(wall=13)) is True
    first, again = store.attempts
    assert again == first and again.event_id == first.event_id
    assert endings(store) == [first]
    assert rec.book.open_duties(A) == ()


def test_the_same_event_id_with_another_content_is_refused_by_the_memory_store() -> None:
    store = MemoryExitDutyStore()
    event = opened()
    assert store.append(event) == 1
    assert store.append(event) == 1
    other = ReasonAdded(
        account_ref=A, position_ticket=7, reason=ManagementReason.HOLDING_RULE, at=NOW, event_id=event.event_id
    )
    with pytest.raises(ExitStoreError):
        store.append(other)
    assert store.events() == (event,)


def test_each_event_gets_its_own_id_when_it_is_made() -> None:
    assert opened().event_id != opened().event_id


# --- U6, U7: per-account lock -----------------------------------------------------------------------------------------


class GatedEnding(MemoryExitDutyStore):
    """Holds every ending in ``append`` until ``release`` is set."""

    def __init__(self) -> None:
        super().__init__()
        self.entered = threading.Event()
        self.release = threading.Event()

    def append(self, event: ExitEvent) -> int:
        if isinstance(event, ExitDone):
            self.entered.set()
            if not self.release.wait(5):
                raise ExitStoreError("porte jamais ouverte")
        return super().append(event)


def gated() -> tuple[ExitRecovery, GatedEnding]:
    store = GatedEnding()
    store.append(opened())
    rec = ExitRecovery(store, FixedClock(AT), accounts=frozenset({A, B}))
    assert rec.rebuild()
    assert rec.positions_read(A, snap(wall=1)) is True
    assert rec.positions_read(B, snap(account=B, wall=1)) is True
    return rec, store


def run(work: Callable[[], object]) -> tuple[threading.Thread, list[object]]:
    out: list[object] = []

    def body() -> None:
        try:
            out.append(work())
        except Exception as error:
            out.append(error)

    thread = threading.Thread(target=body, daemon=True)
    thread.start()
    return thread, out


def test_an_entry_pass_waits_for_the_ending_being_written_on_the_same_account() -> None:
    rec, store = gated()
    reading, read_out = run(lambda: rec.positions_read(A, snap(wall=12)))
    assert store.entered.wait(5)
    entry, entry_out = run(lambda: rec.exits_due(A, as_of=AT))
    entry.join(0.3)
    assert entry.is_alive(), "the entry pass must not read the book while the ending is being written"
    store.release.set()
    reading.join(5)
    entry.join(5)
    assert read_out == [True]
    assert entry_out == [rec.exits_due(A, as_of=AT)]
    assert len(endings(store)) == 1


def test_two_readings_of_the_same_account_write_one_ending() -> None:
    rec, store = gated()
    first, first_out = run(lambda: rec.positions_read(A, snap(wall=12)))
    assert store.entered.wait(5)
    second, second_out = run(lambda: rec.positions_read(A, snap(wall=13)))
    time.sleep(0.2)
    store.release.set()
    first.join(5)
    second.join(5)
    assert first_out == [True] and second_out == [True]
    assert len(endings(store)) == 1


def test_another_account_is_not_held_up() -> None:
    rec, store = gated()
    reading, _ = run(lambda: rec.positions_read(A, snap(wall=12)))
    assert store.entered.wait(5)
    try:
        other, other_out = run(lambda: (rec.exits_due(B, as_of=AT), rec.positions_read(B, snap(account=B, wall=12))))
        other.join(2)
        assert not other.is_alive(), "account B waited for account A's lock"
        (answer,) = other_out
        assert answer == (rec.exits_due(B, as_of=AT), True)
    finally:
        store.release.set()
        reading.join(5)


# --- U8: continuity on replay -----------------------------------------------------------------------------------------


class Rows:
    """Store double that reads back fixed rows: ``read_after(n)`` gives the rows numbered above ``n``."""

    def __init__(self, *rows: tuple[int, ExitEvent], error: ExitStoreError | None = None) -> None:
        self.rows = rows
        self.error = error

    def append(self, event: ExitEvent) -> int:
        raise ExitStoreError("lecture seule")

    def read_after(self, after: int) -> tuple[tuple[int, ExitEvent], ...]:
        if self.error is not None:
            raise self.error
        return tuple(row for row in self.rows if row[0] > after)

    def events(self) -> tuple[ExitEvent, ...]:
        return tuple(event for _, event in self.rows)


@pytest.mark.parametrize(
    "store",
    [
        Rows((1, opened(7)), (3, opened(8))),
        Rows((2, opened(7))),
        Rows((1, opened(7)), (2, opened(8)), (2, opened(9))),
        Rows(error=ExitStoreError("queue tronquée")),
        Rows(error=ExitStoreError("colonne de compte différente de l'événement")),
    ],
    ids=["hole", "missing-first", "duplicate", "truncated-tail", "account-column"],
)
def test_a_damaged_journal_keeps_rebuilding_with_a_critical_log_and_no_answer(store: Rows) -> None:
    rec = ExitRecovery(store, FixedClock(AT), accounts=frozenset({A}))
    with capture_logs() as logs:
        assert rec.rebuild() is False
    assert rec.phase(A) is RecoveryPhase.REBUILDING
    assert rec.positions_read(A, snap(7, 8, 9)) is False
    assert rec.exits_due(A, as_of=AT) is None
    assert [e["log_level"] for e in logs if e["event"] == "exit_journal_unreadable"] == ["critical"]


def test_a_continuous_journal_rebuilds() -> None:
    rec = ExitRecovery(Rows((1, opened(7)), (2, opened(8))), FixedClock(AT), accounts=frozenset({A}))
    assert rec.rebuild() is True
    assert rec.book is not None
    assert [d.position_ticket for d in rec.book.open_duties(A)] == [7, 8]
