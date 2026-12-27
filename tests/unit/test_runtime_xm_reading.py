"""La lecture du compte, une fois par passage (``runtime.xm_reading``)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from tests.factories import NOW
from tests.fake_broker_support import make_broker
from tests.unit.test_mt5_reconcile import MAGIC, order, position
from traderia.control.position_identity import PositionNumbers
from traderia.control.unprotected import EntryRecord
from traderia.control_service.repeated_alerts import REPEAT
from traderia.control_service.xm_loop import BaseLostError
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import BrokerAccountInfo, BrokerOrder, BrokerPosition, BrokerTerminalInfo, FixedClock
from traderia.mt5.attested_positions import UnprovenReadingError
from traderia.mt5.errors import AttestationError
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_reading import AccountReader
from traderia.storage.db.command_journal import CommandJournalError, CommandJournalIntegrityError

pytestmark = pytest.mark.unit

A = "xm-demo-a"
OURS = replace(position(11), ticket=12)
BY_HAND = replace(position(20), magic=0)


@dataclass(frozen=True)
class Attested:
    account_ref: str


class Account:
    """Le terminal, et l'ordre de ce qui est lu."""

    def __init__(self) -> None:
        self.session_epoch, self.ref = 1, A
        self.margin = Decimal(20)
        self.held: tuple[BrokerPosition, ...] = (OURS,)
        self.resting: tuple[BrokerOrder, ...] = (order(5, done=False),)
        self.read: list[str] = []
        self.after_positions: Callable[[], None] = lambda: None
        self.before_attest: Callable[[], None] = lambda: None
        self._terminal = make_broker()

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        assert (symbol, magic, comment) == (None, None, None)  # toutes, sans filtre
        self.read.append("positions")
        found = self.held
        self.after_positions()
        return found

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        self.read.append("orders")
        return self.resting

    def terminal_info(self) -> BrokerTerminalInfo:
        return self._terminal.terminal_info()

    def account_info(self) -> BrokerAccountInfo:
        return replace(self._terminal.account_info(), margin=self.margin)

    def attest(self, epoch: int) -> Attested:
        self.before_attest()
        if epoch != self.session_epoch:
            raise AttestationError("session renouvelée")
        return Attested(account_ref=self.ref)


class Bench:
    def __init__(self) -> None:
        self.clock, self.now = FixedClock(NOW), 1000.0
        self.account = Account()
        self.base_error: Exception | None = None
        self.records = [
            EntryRecord(
                symbol=OURS.symbol, side=OURS.side, status=CommandStatus.FILLED, numbers=frozenset({OURS.identifier})
            )
        ]
        self.reader = AccountReader(
            self.account,
            account_ref=A,
            lease=lambda: 3,
            entries=self.entries,
            clock=self.clock,
            monotonic=lambda: self.now,
            failures=XmFailures(account_ref=A, lease_taken=lambda: False),
        )

    def entries(self) -> list[EntryRecord]:
        self.account.read.append("base")
        if self.base_error is not None:
            raise self.base_error
        return self.records

    def later(self) -> None:
        self.clock.advance(3)
        self.now += 3


@pytest.fixture
def bench() -> Bench:
    return Bench()


def test_one_reading_gives_everything_and_reads_the_base_first(bench: Bench) -> None:
    read = bench.reader.read()
    assert bench.account.read == ["base", "positions", "orders"]
    assert read.positions == (OURS,) and read.orders == bench.account.resting
    assert read.numbers == {PositionNumbers(ticket=12, identifier=11)}
    first, again = read.stops, read.stops
    assert first.reading_id == again.reading_id == read.snapshot.reading_id  # elle ne compte pas pour deux


@pytest.mark.parametrize(
    "error",
    [CommandJournalError("requête trop lente"), CommandJournalIntegrityError("une suite abîmée")],
    ids=["lente", "abimee"],
)
def test_unreadable_entries_never_hide_the_positions(bench: Bench, error: Exception) -> None:
    bench.account.held = (OURS, BY_HAND)
    bench.base_error = error
    read = bench.reader.read()
    assert bench.account.read == ["base", "positions", "orders"]
    assert read.positions == (OURS, BY_HAND) and read.foreign(MAGIC) == (20,)
    assert read.entries is None and read.unexplained(MAGIC) == ()  # rien ne se juge
    assert not read.stops.entries.explain([OURS])  # et aucune n'est dite expliquée


def test_entries_still_unread_are_said_once_then_every_five_minutes(bench: Bench) -> None:
    bench.base_error = CommandJournalError("requête trop lente")
    with capture_logs() as logs:
        for _ in range(3):
            bench.reader.read()
            bench.later()
        bench.now += REPEAT.total_seconds()
        bench.reader.read()
        bench.base_error = None
        for _ in range(2):
            bench.reader.read()
    unread, again = "xm_reading.entries_unread", "xm_reading.entries_read_again"
    assert [log["event"] for log in logs] == [unread, unread, again]


def test_a_lost_base_still_interrupts_the_reading(bench: Bench) -> None:
    bench.base_error = OperationalError("requête", {}, Exception("liaison"), connection_invalidated=True)
    with pytest.raises(BaseLostError):
        bench.reader.read()
    assert bench.account.read == ["base"]


def test_the_hour_is_that_of_the_positions_not_of_the_end(bench: Bench) -> None:
    """Une preuve d'absence demande dix secondes entre deux lectures : une lecture lente ne les offre pas."""
    bench.account.before_attest = bench.later
    read = bench.reader.read()
    assert (read.snapshot.at, read.snapshot.monotonic) == (NOW, 1000.0)
    assert bench.clock.now() == NOW + timedelta(seconds=3)


def test_an_empty_list_with_a_used_margin_is_no_reading(bench: Bench) -> None:
    bench.account.held = ()
    with pytest.raises(UnprovenReadingError):
        bench.reader.read()
    bench.account.margin = Decimal(0)
    assert bench.reader.read().positions == ()


def test_a_ticket_given_twice_is_no_reading(bench: Bench) -> None:
    bench.account.held = (OURS, OURS)
    with pytest.raises(UnprovenReadingError):
        bench.reader.read()


def test_a_session_renewed_meanwhile_keeps_its_own_error(bench: Bench) -> None:
    """La boucle doit prouver de nouveau le compte : elle reconnaît cette erreur-là."""

    def renewed() -> None:
        bench.account.session_epoch = 2

    bench.account.after_positions = renewed
    with pytest.raises(AttestationError):
        bench.reader.read()


def test_another_account_is_no_reading(bench: Bench) -> None:
    bench.account.ref = "xm-demo-b"
    with pytest.raises(UnprovenReadingError):
        bench.reader.read()


def test_foreign_and_unexplained_positions_are_named(bench: Bench) -> None:
    bench.account.held = (OURS, BY_HAND)
    read = bench.reader.read()
    assert (read.foreign(MAGIC), read.unexplained(MAGIC)) == ((20,), ())
    bench.records.clear()
    assert bench.reader.read().unexplained(MAGIC) == (12,)
