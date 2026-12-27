"""Positions sans stop, ou au stop élargi : lesquelles fermer, lesquelles signaler (ADR 0058, § 8)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from decimal import Decimal

import pytest

from tests.fake_broker_support import FX, make_broker, quote
from traderia.control.unprotected import EntryRecord, StopFault, StopFindings, StopReading, StopWatch
from traderia.core.contracts.enums import CommandStatus, Side
from traderia.core.ports import BrokerPosition

pytestmark = pytest.mark.unit

S = CommandStatus
MAGIC = 7001
OTHER = "GBPUSD"
STOP = Decimal("1.0900")


def entry(
    status: CommandStatus = S.FILLED,
    *,
    symbol: str = FX,
    side: Side = Side.BUY,
    of: BrokerPosition | None = None,
    stop: Decimal | None = None,
) -> EntryRecord:
    """``of`` : la position que cette entrée a ouverte, et dont elle porte le numéro."""
    numbers = frozenset[int]() if of is None else frozenset({of.identifier})
    return EntryRecord(symbol=symbol, side=side, status=status, numbers=numbers, confirmed_stop=stop)


class Bench:
    """Un compte, et ce que la base sait de ses entrées."""

    def __init__(self) -> None:
        self.broker = make_broker()
        quote(self.broker, "1.10000", "1.10010")
        self.watch = StopWatch(magic=MAGIC)
        self.entries: list[EntryRecord] = []
        self.now = 1000.0

    def open(self, *, stop: Decimal | None = None, side: Side = Side.BUY, magic: int = MAGIC) -> BrokerPosition:
        ticket = self.broker.inject_position(FX, side, Decimal("0.05"), stop_loss=stop, magic=magic)
        return next(one for one in self.broker.positions() if one.ticket == ticket)

    def reading(self, positions: Iterable[BrokerPosition] | None = None) -> StopReading:
        held = self.broker.positions() if positions is None else tuple(positions)
        return StopReading.take(lambda: self.entries, lambda: held, lambda: self.now)

    def look(self, reading: StopReading | None = None) -> StopFindings:
        return self.watch.look(self.reading() if reading is None else reading)

    def due(self) -> list[int]:
        return [one.ticket for one in self.look().due]


@pytest.fixture
def bench() -> Bench:
    return Bench()


# --- deux lectures ----------------------------------------------------------------------------------------------------


def test_a_position_without_a_stop_is_closed_at_the_second_reading(bench: Bench) -> None:
    held = bench.open()
    bench.entries = [entry(of=held)]
    first = bench.look()
    assert first.due == () and list(first.faults.values()) == [StopFault.MISSING]
    assert bench.due() == [held.ticket]


def test_the_same_reading_seen_twice_is_one_reading(bench: Bench) -> None:
    bench.entries = [entry(of=bench.open())]
    reading = bench.reading()
    assert bench.look(reading).due == () and bench.look(reading).due == ()


def test_a_single_wrong_reading_closes_nothing(bench: Bench) -> None:
    held = bench.open(stop=STOP)
    bench.entries = [entry(of=held)]
    wrong = replace(held, stop_loss=None)
    for _ in range(3):  # une lecture fausse, puis une juste
        assert bench.look(bench.reading([wrong])).due == ()
        assert bench.look() == StopFindings(due=(), faults={})


def test_a_new_ticket_between_the_two_readings_changes_nothing(bench: Bench) -> None:
    held = bench.open()
    bench.entries = [entry(of=held)]
    bench.look()
    ticket = bench.broker.change_ticket(held.ticket)
    assert bench.due() == [ticket]


def test_a_position_with_its_stop_is_never_in_fault(bench: Bench) -> None:
    held = bench.open(stop=STOP)
    bench.entries = [entry(of=held, stop=STOP)]
    for _ in range(3):
        assert bench.look() == StopFindings(due=(), faults={})


# --- l'issue de l'entrée ----------------------------------------------------------------------------------------------


def test_the_entries_are_read_before_the_positions(bench: Bench) -> None:
    """Une issue écrite pendant la lecture des positions n'est pas dans les fiches : elle compte à la suivante.
    L'ordre le dit, jamais une heure : une horloge reculée ne retient rien."""
    held = bench.open()
    bench.entries = [entry(S.SENDING)]
    bench.look()

    def positions() -> tuple[BrokerPosition, ...]:
        bench.entries = [entry(of=held)]
        return bench.broker.positions()

    assert bench.look(StopReading.take(lambda: bench.entries, positions, lambda: bench.now)).due == ()
    assert bench.due() == [held.ticket]


@pytest.mark.parametrize("broken", ["base", "terminal"])
def test_a_reading_that_fails_is_no_reading_at_all(bench: Bench, broken: str) -> None:
    held = bench.open()
    bench.entries = [entry(of=held)]
    bench.look()

    def fails() -> tuple[()]:
        raise OSError("coupure")

    with pytest.raises(OSError, match="coupure"):
        StopReading.take(
            fails if broken == "base" else lambda: bench.entries,
            fails if broken == "terminal" else bench.broker.positions,
            lambda: bench.now,
        )
    assert bench.due() == [held.ticket]  # la première lecture reste valable


@pytest.mark.parametrize("status", [S.SENDING, S.UNKNOWN])
@pytest.mark.parametrize("numbered", [False, True], ids=["sans-numero", "avec-numero"])
def test_an_entry_without_outcome_holds_the_close_and_the_fault_is_still_said(
    bench: Bench, status: CommandStatus, numbered: bool
) -> None:
    held = bench.open()
    bench.entries = [entry(status, of=held if numbered else None)]
    for _ in range(40):
        found = bench.look()
        assert found.due == () and list(found.faults.values()) == [StopFault.MISSING]
    bench.entries = [entry(of=held)]
    assert bench.due() == [held.ticket]  # à la lecture suivante


@pytest.mark.parametrize(
    "other",
    [entry(S.UNKNOWN, symbol=OTHER), entry(S.UNKNOWN, side=Side.SELL)],
    ids=["autre-symbole", "autre-sens"],
)
def test_an_entry_that_cannot_be_its_own_holds_nothing(bench: Bench, other: EntryRecord) -> None:
    held = bench.open()
    bench.entries = [entry(), other]  # la sienne est exécutée, son numéro s'est perdu
    bench.look()
    assert bench.due() == [held.ticket]


def test_a_position_whose_entry_is_known_never_waits_for_another_one(bench: Bench) -> None:
    held = bench.open()
    bench.entries = [entry(of=held), entry(S.UNKNOWN)]
    bench.look()
    assert bench.due() == [held.ticket]


# --- une entrée a pu l'ouvrir -----------------------------------------------------------------------------------------


@pytest.mark.parametrize("status", [S.SENT, S.FILLED, S.PARTIALLY_FILLED])
def test_an_executed_entry_whose_number_is_lost_explains_it(bench: Bench, status: CommandStatus) -> None:
    held = bench.open()
    bench.entries = [entry(status)]
    bench.look()
    assert bench.due() == [held.ticket]


@pytest.mark.parametrize(
    "entries",
    [
        [],
        [entry(S.PENDING), entry(S.REJECTED), entry(S.FAILED), entry(S.EXPIRED), entry(S.CANCELLED)],
        [entry(symbol=OTHER), entry(side=Side.SELL)],
    ],
    ids=["base-vide", "aucune-executee", "autre-symbole-ou-sens"],
)
def test_a_position_no_entry_explains_is_said_and_never_closed(bench: Bench, entries: list[EntryRecord]) -> None:
    """Notre numéro magique ne suffit pas : base restaurée, ou autre outil au même numéro."""
    bench.open()
    bench.entries = entries
    for _ in range(5):
        found = bench.look()
        assert found.due == () and list(found.faults.values()) == [StopFault.UNEXPLAINED]


@pytest.mark.parametrize("second_stop", [None, STOP], ids=["sans-stop", "avec-stop"])
@pytest.mark.parametrize("status", [S.FILLED, S.UNKNOWN])
def test_an_entry_without_a_number_explains_one_position_only(
    bench: Bench, second_stop: Decimal | None, status: CommandStatus
) -> None:
    """L'une des deux n'est pas à nous, et rien ne dit laquelle."""
    first, second = bench.open(), bench.open(stop=second_stop)
    bench.entries = [entry(status)]
    for _ in range(3):
        found = bench.look()
        assert found.due == () and set(found.faults.values()) == {StopFault.UNEXPLAINED}
        assert len(found.faults) == (2 if second_stop is None else 1)
    bench.entries = [entry(), entry(of=second)]  # le numéro de la seconde se retrouve
    assert first.ticket in bench.due()


def test_two_entries_without_a_number_explain_two_positions(bench: Bench) -> None:
    held = [bench.open().ticket, bench.open().ticket]
    bench.entries = [entry(), entry()]
    bench.look()
    assert bench.due() == held


def test_the_count_is_by_symbol_and_by_side(bench: Bench) -> None:
    bought, sold = bench.open(), bench.open(side=Side.SELL)
    bench.entries = [entry(), entry()]  # deux achats n'expliquent pas une vente
    bench.look()
    found = bench.look()
    assert [one.ticket for one in found.due] == [bought.ticket]
    assert {one.ticket: fault for one, fault in found.faults.items()} == {
        bought.ticket: StopFault.MISSING,
        sold.ticket: StopFault.UNEXPLAINED,
    }


def test_a_foreign_position_never_uses_up_one_of_our_entries(bench: Bench) -> None:
    held = bench.open()
    bench.open(magic=0)
    bench.entries = [entry()]
    bench.look()
    assert bench.due() == [held.ticket]


def test_a_number_found_later_closes_it_at_once(bench: Bench) -> None:
    held = bench.open()
    assert bench.due() == [] and bench.due() == []
    bench.entries = [entry(of=held)]
    assert bench.due() == [held.ticket]


# --- ce qui se signale sans se fermer ---------------------------------------------------------------------------------


@pytest.mark.parametrize("magic", [0, MAGIC + 1], ids=["a-la-main", "autre-programme"])
def test_a_foreign_position_without_a_stop_is_said_and_never_closed(bench: Bench, magic: int) -> None:
    held = bench.open(magic=magic)
    bench.entries = [entry(), entry(of=held)]  # même un numéro qui coïncide n'y change rien
    for _ in range(5):
        found = bench.look()
        assert found.due == () and list(found.faults.values()) == [StopFault.FOREIGN_MISSING]


@pytest.mark.parametrize(
    ("side", "stop", "confirmed", "wider"),
    [
        (Side.BUY, "1.0890", "1.0900", True),
        (Side.BUY, "1.0910", "1.0900", False),
        (Side.SELL, "1.1110", "1.1100", True),
        (Side.SELL, "1.1090", "1.1100", False),
    ],
    ids=["achat-elargi", "achat-resserre", "vente-elargie", "vente-resserree"],
)
def test_a_wider_stop_is_said_and_never_closes(
    bench: Bench, side: Side, stop: str, confirmed: str, wider: bool
) -> None:
    held = bench.open(stop=Decimal(stop), side=side)
    bench.entries = [entry(of=held, side=side, stop=Decimal(confirmed))]
    for _ in range(3):
        found = bench.look()
        assert found.due == () and list(found.faults.values()) == ([StopFault.WIDER] if wider else [])


def test_the_number_of_orders_placed_by_hand_is_refused() -> None:
    with pytest.raises(ValueError, match="ouvertes à la main"):
        StopWatch(magic=0)
