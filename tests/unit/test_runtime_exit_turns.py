"""``ExitTurns`` et ``DueReads`` : à qui va la réserve des lectures, et quand elle s'ouvre (ADR 0024, amendement 2)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from datetime import UTC, datetime

import pytest

from traderia.control.exits import ExitDuty, IssuedExit
from traderia.control_service.loop import DueExit
from traderia.core.contracts.enums import ManagementReason, RequestCategory
from traderia.core.ids import uuid7
from traderia.mt5.dispatch import Command
from traderia.mt5.exit_reads import READS_OF_A_CLOSE, NothingCounted
from traderia.runtime.exit_turns import DueReads, ExitTurns

pytestmark = pytest.mark.unit

SINCE = datetime(2027, 3, 11, 9, 0, tzinfo=UTC)


def due(ticket: int) -> DueExit:
    return DueExit(position_ticket=ticket, order_ticket=None, due_since=SINCE)


def duty(ticket: int, *, tried: bool = False) -> ExitDuty:
    before = (IssuedExit(command_id=uuid7(), expires_at=SINCE),) if tried else ()
    return ExitDuty(account_ref="a", position_ticket=ticket, reason=ManagementReason.MISSING_STOP, commands=before)


def tickets(turns: ExitTurns, *asked: int) -> list[int | None]:
    return [one.position_ticket for one in turns.order(due(ticket) for ticket in asked)]


def test_a_new_exit_goes_first_once_then_the_one_that_waited_longest() -> None:
    turns = ExitTurns()
    assert tickets(turns, 3, 1, 2) == [3, 1, 2]  # l'ordre reçu, tant que personne n'a rien eu
    for ticket in (1, 2, 3):
        assert turns.take(ticket)
    turns.begin()
    assert tickets(turns, 3, 1, 2) == [1, 2, 3]
    assert tickets(turns, 3, 4, 1, 2) == [4, 1, 2, 3]
    assert turns.take(1) and turns.take(4)
    assert tickets(turns, 1, 2, 3, 4) == [2, 3, 1, 4]


def test_an_exit_is_served_once_per_pass() -> None:
    turns = ExitTurns()
    assert turns.take(1) and not turns.take(1)
    turns.begin()
    assert turns.take(1)


def test_an_exit_that_ended_is_new_when_it_comes_back() -> None:
    turns = ExitTurns()
    assert turns.take(1) and turns.take(2)
    turns.keep((due(2),))
    assert tickets(turns, 2, 1) == [1, 2]


class Reserve:
    def __init__(self) -> None:
        self.opened: list[int] = []
        self.inside = False

    def signed(self, command: Command) -> AbstractContextManager[None]:
        return NothingCounted().signed(command)

    @contextmanager
    def due(self, duty: ExitDuty) -> Iterator[None]:
        self.opened.append(duty.position_ticket)
        self.inside = True
        try:
            yield
        finally:
            self.inside = False


class Minute:
    def __init__(self, places: int, *, sends: int = 9, journal_unread: bool = False) -> None:
        self.journal_unread = journal_unread
        self._places = {RequestCategory.INFO: places, RequestCategory.TRADE: sends}

    def minute_places(self, category: RequestCategory, *, for_exit: bool = False) -> int:
        assert for_exit
        return self._places[category]

    def least_seconds(self, category: RequestCategory, requests: int, *, for_exit: bool = False) -> float:
        assert category is RequestCategory.INFO and for_exit
        return requests / 10


def reads(
    reserve: Reserve, minute: Minute, *, send: bool = True, untried: int = 0, turns: ExitTurns | None = None
) -> DueReads:
    return DueReads(
        reserve,
        places=minute,
        send=lambda _first: send,
        turns=ExitTurns() if turns is None else turns,
        seen=lambda: None,
        untried=lambda: untried,
    )


def test_the_second_attempt_of_a_pass_reads_in_the_ordinary_share() -> None:
    reserve = Reserve()
    asked = reads(reserve, Minute(READS_OF_A_CLOSE))
    with asked.opened(duty(7)):
        assert reserve.inside
    with asked.opened(duty(7)):
        assert not reserve.inside
    assert reserve.opened == [7]


def test_the_block_closes_after_an_error() -> None:
    reserve = Reserve()
    with pytest.raises(RuntimeError, match="lecture"), reads(reserve, Minute(READS_OF_A_CLOSE)).opened(duty(7)):
        raise RuntimeError("lecture")
    assert not reserve.inside


@pytest.mark.parametrize(
    ("minute", "room"),
    [
        pytest.param(Minute(READS_OF_A_CLOSE), True, id="toute-une-fermeture"),
        pytest.param(Minute(READS_OF_A_CLOSE - 1), False, id="une-place-de-moins"),
        pytest.param(Minute(199, journal_unread=True), False, id="journal-des-quotas-illisible"),
    ],
)
def test_nothing_starts_without_the_room_of_a_whole_close(minute: Minute, room: bool) -> None:
    assert reads(Reserve(), minute).room(duty(7)) is room
    assert not reads(Reserve(), minute, send=False).room(duty(7))


@pytest.mark.parametrize(
    ("untried", "sends", "leaves"),
    [
        pytest.param(0, 1, True, id="personne-a-qui-laisser"),
        pytest.param(2, 2, False, id="tout-juste-les-places-des-autres"),
        pytest.param(2, 3, True, id="une-de-plus"),
        pytest.param(20, 6, False, id="six-places-gardees-au-plus"),
        pytest.param(20, 7, True, id="et-jamais-davantage"),
    ],
)
def test_only_a_new_try_leaves_places_to_the_others(untried: int, sends: int, leaves: bool) -> None:
    asked = reads(Reserve(), Minute(READS_OF_A_CLOSE, sends=sends), untried=untried)
    assert asked.room(duty(7, tried=True)) is leaves
    assert asked.room(duty(7))


# --- combien commencent à un passage ----------------------------------------------------------------------------------


def test_the_place_of_the_send_is_asked_for_the_moment_after_the_first_reads() -> None:
    asked: list[float] = []

    def send(first: float) -> bool:
        asked.append(first)
        return True

    minute = Minute(READS_OF_A_CLOSE)
    due_reads = DueReads(Reserve(), places=minute, send=send, turns=ExitTurns(), seen=lambda: None, untried=lambda: 0)
    assert due_reads.room(duty(7)) and asked == [0.5]  # cinq lectures, chacune d'un dixième de seconde au moins


def test_the_tries_of_an_exit_count_even_when_nothing_was_signed() -> None:
    turns = ExitTurns()
    assert turns.tries(duty(1)) == 0 and turns.tries(duty(1, tried=True)) == 1
    for tries in (1, 2, 3):
        turns.begin()
        assert turns.take(1) and not turns.take(1)  # le second essai du même passage n'en est pas un de plus
        turns.keep((due(1),))  # encore due à la fin du passage : ses essais restent comptés
        assert turns.tries(duty(1)) == tries and turns.tries(duty(1, tried=True)) == tries
    turns.keep(())
    assert turns.tries(duty(1)) == 0


@pytest.mark.parametrize(
    ("before", "others", "leaves"),
    [
        pytest.param(0, 3, True, id="premiere-fois-quatrieme-du-passage"),
        pytest.param(0, 4, False, id="premiere-fois-cinquieme"),
        pytest.param(1, 3, True, id="deuxieme-essai-comme-un-premier"),
        pytest.param(1, 4, False, id="deuxieme-essai-cinquieme"),
        pytest.param(2, 0, True, id="troisieme-essai-seul"),
        pytest.param(2, 1, False, id="troisieme-essai-apres-une-autre"),
    ],
)
def test_how_many_closes_start_in_one_pass(before: int, others: int, leaves: bool) -> None:
    turns = ExitTurns()
    asked = reads(Reserve(), Minute(READS_OF_A_CLOSE), turns=turns)
    for _ in range(before):
        assert turns.take(7)
        turns.begin()
    for other in range(others):
        assert turns.take(100 + other)
    assert asked.room(duty(7)) is leaves


def test_an_exit_already_started_keeps_its_turn_for_the_rest_of_the_pass() -> None:
    """La base a coupé sa signature : elle se refait au même passage, même si d'autres ont commencé depuis."""
    turns = ExitTurns()
    asked = reads(Reserve(), Minute(READS_OF_A_CLOSE), turns=turns)
    for _ in range(2):
        assert turns.take(7)
        turns.begin()
    for ticket in (7, 101, 102, 103, 104):
        assert turns.take(ticket)
    assert asked.room(duty(7)) and not asked.room(duty(8))
