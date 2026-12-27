"""Position sans stop dont l'entrée reste sans issue : fermée après 60 secondes, si tout prouve qu'elle est la nôtre
(``control.overdue_outcomes``, suivi par ``control.unprotected.StopWatch``)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from decimal import Decimal

import pytest
from structlog.testing import capture_logs

from tests.fake_broker_support import FX
from tests.unit import test_control_service_stop_exits as service
from tests.unit.test_control_unprotected import MAGIC, OTHER, STOP, Bench
from traderia.control.overdue_outcomes import PATIENCE
from traderia.control.unprotected import EntryRecord, StopFault, StopFindings
from traderia.core.contracts.enums import CommandStatus, ManagementReason, Side
from traderia.core.ports import BrokerPosition

pytestmark = pytest.mark.unit

S = CommandStatus
WAIT = PATIENCE.total_seconds()
VOLUME = Decimal("0.05")  # celui des positions du banc


def entry(
    status: CommandStatus = S.UNKNOWN,
    *,
    symbol: str = FX,
    side: Side = Side.BUY,
    volume: Decimal | None = VOLUME,
    before: Iterable[int] | None = (),
    of: BrokerPosition | None = None,
) -> EntryRecord:
    return EntryRecord(
        symbol=symbol,
        side=side,
        status=status,
        numbers=frozenset() if of is None else frozenset({of.identifier}),
        volume=volume,
        numbers_before=None if before is None else frozenset(before),
    )


def after(bench: Bench, seconds: float = WAIT) -> StopFindings:
    """Une première lecture sans stop, puis une autre après ``seconds``."""
    bench.look()
    bench.now += seconds
    return bench.look()


@pytest.fixture
def bench() -> Bench:
    return Bench()


@pytest.mark.parametrize("status", [S.SENDING, S.UNKNOWN])
@pytest.mark.parametrize("numbered", [False, True], ids=["sans-numero", "avec-numero"])
def test_it_closes_after_the_wait_and_never_before(bench: Bench, status: CommandStatus, numbered: bool) -> None:
    held = bench.open()
    bench.entries = [entry(status, of=held if numbered else None)]
    early = after(bench, WAIT - 1)
    assert (early.due, early.overdue, list(early.faults.values())) == ((), (), [StopFault.MISSING])
    bench.now += 1
    late = bench.look()
    assert (late.due, [one.ticket for one in late.overdue]) == ((), [held.ticket])


def test_the_wait_alone_closes_nothing_without_a_new_reading(bench: Bench) -> None:
    bench.open()
    bench.entries = [entry()]
    reading = bench.reading()
    bench.look(reading)
    bench.now += 10 * WAIT
    assert bench.look(reading).overdue == ()


@pytest.mark.parametrize("gone", ["stop-revenu", "position-disparue"])
def test_a_stop_put_back_or_a_position_gone_starts_the_wait_again(bench: Bench, gone: str) -> None:
    held = bench.open()
    bench.entries = [entry()]
    bench.look()
    bench.now += WAIT - 1
    bench.look(bench.reading([] if gone == "position-disparue" else [replace(held, stop_loss=STOP)]))
    bench.now += 1
    assert bench.look().overdue == ()
    bench.now += WAIT
    assert len(bench.look().overdue) == 1


def test_an_outcome_known_meanwhile_follows_the_ordinary_rule(bench: Bench) -> None:
    held = bench.open()
    bench.entries = [entry()]
    bench.look()
    bench.entries = [entry(S.FILLED, of=held)]
    bench.now += 2
    found = bench.look()
    assert ([one.ticket for one in found.due], found.overdue) == ([held.ticket], ())


@pytest.mark.parametrize("magic", [0, MAGIC + 1], ids=["a-la-main", "autre-programme"])
def test_a_foreign_position_never_closes_here(bench: Bench, magic: int) -> None:
    bench.open(magic=magic)
    bench.entries = [entry()]
    found = after(bench)
    assert (found.overdue, list(found.faults.values())) == ((), [StopFault.FOREIGN_MISSING])


@pytest.mark.parametrize(
    "wrong",
    [
        entry(symbol=OTHER),
        entry(side=Side.SELL),
        entry(volume=VOLUME - Decimal("0.01")),
        entry(volume=None),
        entry(before=None),
        entry(S.PENDING),
        entry(S.REJECTED),
    ],
    ids=["symbole", "sens", "volume-trop-petit", "volume-inconnu", "liste-inconnue", "pas-partie", "refusee"],
)
def test_an_entry_that_proves_nothing_closes_nothing(bench: Bench, wrong: EntryRecord) -> None:
    bench.open()
    bench.entries = [wrong]
    found = after(bench)
    assert (found.due, found.overdue, len(found.faults)) == ((), (), 1)


def test_a_part_of_the_volume_is_enough(bench: Bench) -> None:
    bench.open()
    bench.entries = [entry(volume=10 * VOLUME)]
    assert len(after(bench).overdue) == 1


@pytest.mark.parametrize("number", ["ticket", "identifier"])
def test_a_position_already_there_before_the_send_is_not_its_own(bench: Bench, number: str) -> None:
    held = bench.open()
    bench.broker.change_ticket(held.ticket)
    [held] = bench.broker.positions()
    bench.entries = [entry(before=[getattr(held, number)])]
    assert after(bench).overdue == ()


def test_a_number_two_entries_claim_proves_nothing(bench: Bench) -> None:
    held = bench.open()
    bench.entries = [entry(of=held), entry(of=held)]
    assert after(bench).overdue == ()


# --- chaque position inexpliquée a son entrée -------------------------------------------------------------------------


@pytest.mark.parametrize("second_stop", [None, STOP], ids=["sans-stop", "avec-stop"])
def test_one_entry_for_two_positions_closes_neither(bench: Bench, second_stop: Decimal | None) -> None:
    bench.open()
    bench.open(stop=second_stop)
    bench.entries = [entry()]
    assert after(bench).overdue == ()
    bench.entries = [entry(), entry()]
    assert len(bench.look().overdue) == (2 if second_stop is None else 1)


def test_an_unexplained_position_on_another_symbol_or_side_holds_the_close_too(bench: Bench) -> None:
    """Texte accepté : chaque position encore inexpliquée du programme, pas seulement celles du même symbole."""
    held = bench.open()
    bench.open(stop=Decimal("1.2000"), side=Side.SELL)
    bench.entries = [entry()]
    assert after(bench).overdue == ()
    bench.entries = [entry(), entry(S.FILLED, side=Side.SELL)]
    assert [one.ticket for one in bench.look().overdue] == [held.ticket]


def test_an_unexplained_position_holds_the_close_of_a_named_one(bench: Bench) -> None:
    held = bench.open()
    bench.open(stop=STOP)
    bench.entries = [entry(of=held)]
    assert after(bench).overdue == ()


def test_each_position_must_fit_its_own_entry(bench: Bench) -> None:
    """Deux positions, deux entrées, mais aucune des deux n'explique la seconde position."""
    bench.open()
    second = bench.open(stop=STOP)
    bench.entries = [entry(before=[second.ticket]), entry(before=[second.ticket])]
    assert after(bench).overdue == ()


@pytest.mark.parametrize("swapped", [False, True])
def test_the_order_of_the_entries_changes_nothing(bench: Bench, swapped: bool) -> None:
    """La première entrée explique les deux positions, la seconde une seule : il faut les attribuer dans le bon sens."""
    first, second = bench.open(), bench.open()
    entries = [entry(), entry(before=[second.ticket])]
    bench.entries = entries[::-1] if swapped else entries
    assert {one.ticket for one in after(bench).overdue} == {first.ticket, second.ticket}


def test_an_executed_entry_explains_a_neighbour_but_never_proves_this_one(bench: Bench) -> None:
    held = bench.open()
    bench.entries = [entry(S.FILLED, volume=VOLUME), entry(volume=VOLUME - Decimal("0.01"))]
    assert after(bench).overdue == ()  # l'issue inconnue ne peut pas être la sienne : trop petite
    bench.entries = [entry(S.FILLED, volume=VOLUME), entry()]
    assert [one.ticket for one in bench.look().overdue] == [held.ticket]


# --- au carnet --------------------------------------------------------------------------------------------------------


def test_the_close_is_written_once_and_names_the_unknown_outcome() -> None:
    bench = service.Bench()
    ticket = bench.open()
    bench.entries = [entry()]
    with capture_logs() as logs:
        for _ in range(int(WAIT / service.PASS)):
            assert bench.decide()
        assert bench.events() == []
        assert bench.decide() and bench.decide()
    assert bench.recovery.book is not None
    assert bench.recovery.book.reasons(service.A, ticket) == (ManagementReason.MISSING_STOP,)
    closing = [log for log in logs if log["event"] == "stop_exits.closing"]
    assert [(log["position_tickets"], log["entry_unsettled"]) for log in closing] == [([ticket], [ticket])]
    assert bench.exits.faulty  # les entrées restent fermées
