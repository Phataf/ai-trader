"""Ce que le compte portait juste avant l'envoi d'une entrée (``mt5.entry_start``), écrit avec « j'envoie »."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from decimal import Decimal
from uuid import UUID

import pytest

from tests.dispatch_support import REDUCTIONS, Answer, Command, World, entry, pending_entry
from tests.fake_broker_support import make_broker
from tests.gateway_support import A, Desk, MemoryJournal, RefusedError
from tests.modification_support import no_previous_modification
from tests.unit.test_mt5_reconcile import order, position
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import (
    BrokerAccountInfo,
    BrokerDisconnectedError,
    BrokerError,
    BrokerOrder,
    BrokerPosition,
    BrokerTerminalInfo,
)
from traderia.mt5.dispatch import Dispatcher
from traderia.mt5.entry_start import EntryStart
from traderia.mt5.errors import AttestationError
from traderia.mt5.gateway import AccountGateway, GatewayClosedError

pytestmark = pytest.mark.unit

S = CommandStatus


@dataclass(frozen=True)
class Attested:
    account_ref: str = A


class Account:
    """Le terminal : un ordre en attente n° 5, et une position n° 12 dont l'identifiant est 11."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.session_epoch, self.generation = 1, 3
        self.linked, self.margin = True, Decimal(20)
        self.after_positions: Callable[[], None] = lambda: None
        self._terminal = make_broker()
        self.error: Exception | None = None
        self.slow = 0
        self.orders: tuple[BrokerOrder, ...] = (order(5, done=False),)
        self.held: tuple[BrokerPosition, ...] = (replace(position(11), ticket=12),)
        self.after_orders: Callable[[], None] = lambda: None

    def open_orders(self) -> tuple[BrokerOrder, ...]:
        self.world.events.append("read")
        found = self.orders
        self.after_orders()
        return found

    def positions(self) -> tuple[BrokerPosition, ...]:
        self.world.clock.advance(self.slow)
        if self.error is not None:
            raise self.error
        found = self.held
        self.after_positions()
        return found

    def terminal_info(self) -> BrokerTerminalInfo:
        return replace(self._terminal.terminal_info(), connected=self.linked)

    def account_info(self) -> BrokerAccountInfo:
        return replace(self._terminal.account_info(), margin=self.margin)

    def attest(self, epoch: int) -> Attested:
        if epoch != self.session_epoch:
            raise AttestationError("session renouvelée")
        return Attested()


class Starts:
    """Le journal du banc, avec la liste reçue."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.written: dict[UUID, frozenset[int]] = {}

    def start_entry(self, command_id: UUID, reason: str, numbers_before: frozenset[int]) -> None:
        self.world.move(command_id, S.PENDING, S.SENDING, reason)
        self.written[command_id] = numbers_before


class Bench:
    def __init__(self, sent: Command) -> None:
        self.sent = sent
        self.world = World(sent)
        self.account, self.journal = Account(self.world), Starts(self.world)
        self.dispatcher = Dispatcher(
            journal=self.world,
            verify=self.world.verify,
            prepare=self.world.prepare,
            entry_doubts=self.world.entry_doubts,
            stop_move_unknown=self.world.stop_move_unknown,
            stop_state=self.world.stop_state,
            clock=self.world.clock,
            modifications=no_previous_modification(),
            starts=EntryStart(self.account, self.journal, lease=lambda: self.account.generation),
        )

    def dispatch(self) -> CommandStatus:
        return self.dispatcher.dispatch(self.sent)


# --- l'envoi ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("make", [entry, pending_entry])
def test_an_entry_leaves_with_everything_the_account_held(make: Callable[[], Command]) -> None:
    bench = Bench(make())
    bench.dispatch()
    assert bench.world.sends == 1
    assert bench.journal.written == {bench.sent.command_id: frozenset({5, 11, 12})}


def test_an_empty_account_is_written_as_an_empty_list() -> None:
    bench = Bench(entry())
    bench.account.orders, bench.account.held, bench.account.margin = (), (), Decimal(0)
    bench.dispatch()
    assert bench.journal.written == {bench.sent.command_id: frozenset()}


def test_the_list_is_read_last_and_the_deadline_is_checked_after_it() -> None:
    bench = Bench(entry())
    bench.dispatch()
    events = bench.world.events
    assert events.index("prepare") < events.index("read") < events.index("move:SENDING") < events.index("send")
    assert "verify" in events[events.index("read") : events.index("move:SENDING")]


def _empty_too_soon(account: Account) -> None:
    """Juste après une connexion : le compte porte des positions, et le terminal n'en rend aucune."""
    account.orders, account.held = (), ()


def _session_changed(account: Account) -> None:
    account.after_positions = lambda: setattr(account, "session_epoch", 2)


def _link_lost(account: Account) -> None:
    account.after_positions = lambda: setattr(account, "linked", False)


def _lease_taken(account: Account) -> None:
    account.after_positions = lambda: setattr(account, "generation", 4)


def _twice(account: Account) -> None:
    account.held *= 2


@pytest.mark.parametrize(
    "defect",
    [_empty_too_soon, _session_changed, _link_lost, _lease_taken, _twice],
    ids=["vide-avec-marge", "session", "liaison", "bail", "ticket-double"],
)
def test_a_list_that_may_be_false_is_never_written(defect: Callable[[Account], None]) -> None:
    bench = Bench(entry())
    defect(bench.account)
    assert bench.dispatch() is S.REJECTED
    assert bench.world.sends == 0 and bench.journal.written == {}


def test_an_order_that_fills_between_the_two_readings_is_still_there() -> None:
    bench = Bench(entry())
    bench.account.held = ()

    def fills() -> None:
        bench.account.orders, bench.account.held = (), (position(5),)

    bench.account.after_orders = fills
    bench.dispatch()
    assert bench.journal.written == {bench.sent.command_id: frozenset({5})}


@pytest.mark.parametrize("error", [BrokerError("quota"), BrokerDisconnectedError("terminal"), ValueError("ticket")])
def test_without_that_reading_the_entry_is_refused_for_sure(error: Exception) -> None:
    bench = Bench(entry())
    bench.account.error = error
    assert bench.dispatch() is S.REJECTED
    assert bench.world.moves == [(S.PENDING, S.REJECTED)]
    assert bench.world.sends == 0 and bench.journal.written == {}


def test_an_entry_expired_during_the_reading_never_leaves() -> None:
    bench = Bench(entry())
    bench.account.slow = 3600
    assert bench.dispatch() is S.EXPIRED
    assert bench.world.sends == 0 and bench.journal.written == {}


@pytest.mark.parametrize("make", REDUCTIONS)
def test_an_exit_never_reads_that_list_and_never_waits_for_it(make: Callable[[], Command]) -> None:
    bench = Bench(make())
    bench.account.error = BrokerError("illisible")
    bench.dispatch()
    assert "read" not in bench.world.events
    assert bench.world.sends == 1 and bench.journal.written == {}


def test_a_lost_answer_keeps_the_list() -> None:
    bench = Bench(entry())
    bench.world.answer = Answer.LOST_EXECUTED
    assert bench.dispatch() is S.UNKNOWN
    assert bench.journal.written == {bench.sent.command_id: frozenset({5, 11, 12})}


# --- la passerelle ----------------------------------------------------------------------------------------------------


class StartingJournal(MemoryJournal):
    def __init__(self, *commands: Command) -> None:
        super().__init__(*commands)
        self.numbers: dict[UUID, frozenset[int]] = {}

    def start_entry(self, command_id: UUID, reason: str, numbers_before: frozenset[int]) -> None:
        self.move(command_id, S.PENDING, S.SENDING, reason)
        self.numbers[command_id] = numbers_before


def gateway(journal: StartingJournal, desk: Desk, *, starts: bool = True) -> AccountGateway:
    the_gateway = AccountGateway(
        journal,
        account_ref=A,
        reread=lambda: None,
        book_open=lambda account_ref: True,
        entry_gate=lambda account_ref: (),
        nothing_written=lambda error: isinstance(error, RefusedError),
        clock=desk.clock,
        starts=journal if starts else None,
    )
    assert the_gateway.rebuild()
    return the_gateway


@pytest.fixture
def journal() -> StartingJournal:
    return StartingJournal(entry())


@pytest.fixture
def desk(journal: StartingJournal) -> Desk:
    return Desk(journal, journal.states, list(journal.commands.values()))


def test_the_gateway_passes_the_list_to_its_journal(journal: StartingJournal, desk: Desk) -> None:
    [command_id] = journal.commands
    gateway(journal, desk).start_entry(command_id, "appel", frozenset({5}))
    assert journal.states[command_id] is S.SENDING and journal.numbers == {command_id: frozenset({5})}


@pytest.mark.parametrize(
    ("error", "still_open"), [(RefusedError(), True), (OSError(), False)], ids=["refus-certain", "ecriture-incertaine"]
)
def test_a_failed_start_follows_the_rule_of_every_other_write(
    journal: StartingJournal, desk: Desk, error: Exception, still_open: bool
) -> None:
    [command_id] = journal.commands
    the_gateway = gateway(journal, desk)
    journal.plan["move:SENDING"] = (error, False)
    with pytest.raises(type(error)):
        the_gateway.start_entry(command_id, "appel", frozenset())
    assert (the_gateway.exits_open, the_gateway.entries_open) == (still_open, False)


def test_a_gateway_without_that_journal_writes_nothing(journal: StartingJournal, desk: Desk) -> None:
    [command_id] = journal.commands
    the_gateway = gateway(journal, desk, starts=False)
    with pytest.raises(ValueError, match="avant l'envoi"):
        the_gateway.start_entry(command_id, "appel", frozenset())
    assert journal.states[command_id] is S.PENDING and not the_gateway.exits_open


def test_a_closed_gateway_starts_nothing(journal: StartingJournal, desk: Desk) -> None:
    [command_id] = journal.commands
    with pytest.raises(GatewayClosedError):
        desk.gateway.start_entry(command_id, "appel", frozenset())
    assert journal.states[command_id] is S.PENDING
