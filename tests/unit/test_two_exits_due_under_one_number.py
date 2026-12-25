"""Deux sorties dues **en même temps** sous un même numéro : chacune suit la sienne, à chaque étape de l'envoi.

Suite de ``test_a_number_shared_by_two_positions``, sur le même banc : courtier inventé, base en mémoire.
"""

from __future__ import annotations

from dataclasses import replace

import pytest
from structlog.testing import capture_logs

from tests.control_service_support import A
from tests.factories import NOW
from tests.unit.test_a_number_shared_by_two_positions import (
    FIRST,
    KINDS,
    RULE,
    SECOND,
    SHARED,
    STOP,
    Readings,
    Shared,
    bench,
)
from tests.unit.test_control_positions_snapshot_read import Reader
from tests.unit.test_exit_follows_its_position import renumbered
from traderia.control.absence import read_snapshot
from traderia.control.exit_book import ExitBook, ExitBookError, ExitOpened, MemoryExitDutyStore, ReasonAdded
from traderia.control.exits import CommandReading, ExitDuty, ExitStep, PositionsReading, next_step
from traderia.control.position_identity import PositionNumbers
from traderia.control_service.exit_alerts import WaitCause
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.loop import DueExit
from traderia.core.ids import uuid7

pytestmark = pytest.mark.unit
__all__ = ["bench"]  # le montage du premier fichier


def both_due(bench: Shared, kind: str) -> tuple[DueExit, DueExit]:
    """La première a disparu, une seule lecture le dit : sa sortie est encore due. La seconde porte son numéro, et elle
    est due aussi."""
    shared = bench.number_the_first(kind)
    bench.decided(shared, STOP)
    bench.clock.advance(1)
    bench.stop_the_first()
    bench.open_the_second(shared, kind)
    assert bench.feed.read()
    bench.decided(shared, RULE)
    due = bench.due_exits()
    assert due is not None
    first, second = due
    assert first.position_ticket == second.position_ticket == shared
    return first, second


@pytest.mark.parametrize("kind", KINDS)
def test_each_exit_due_names_its_own_position_and_its_own_hour(bench: Shared, kind: str) -> None:
    first, second = both_due(bench, kind)
    (held,) = bench.path.broker.positions()
    assert (first.position_identifier, second.position_identifier) == (bench.identifier, held.identifier)
    assert first.due_since < second.due_since


@pytest.mark.parametrize("kind", KINDS)
def test_the_second_leaves_at_once_even_while_the_exit_of_the_first_is_not_over(bench: Shared, kind: str) -> None:
    for due in both_due(bench, kind):
        bench.sender.act(due)
    assert bench.reasons() == [RULE] and bench.held() == set()


@pytest.mark.parametrize("kind", KINDS)
def test_a_doubt_on_the_first_is_told_as_a_doubt_even_when_the_second_is_read(bench: Shared, kind: str) -> None:
    """Une position inconnue est peut-être la première, rouverte. La seconde, lue sous le numéro commun, ne lève pas ce
    doute."""
    first, _second = both_due(bench, kind)
    bench.open()
    assert bench.sender._act(first) == (True, WaitCause.POSITION_DOUBT)
    assert bench.sent == []


def never_read(_command_id: object) -> CommandReading | None:
    raise AssertionError("aucune commande n'a été signée")


@pytest.mark.parametrize("identifier", [SECOND, SHARED])
def test_the_presence_of_the_second_never_asks_for_a_close_of_the_first(identifier: int) -> None:
    read = PositionsReading(
        at=NOW,
        tickets=frozenset({SHARED}),
        numbers=frozenset({PositionNumbers(ticket=SHARED, identifier=identifier)}),
    )
    duty = ExitDuty(account_ref=A, position_ticket=SHARED, reason=STOP, commands=(), position_identifier=FIRST)
    assert next_step(duty, positions=read, read=never_read, now=NOW).step is ExitStep.DONE


def test_the_second_read_under_the_common_number_never_lifts_the_doubt_on_the_first() -> None:
    """La position 900 est peut-être la première, rouverte par le serveur : sa sortie ne finit pas."""
    exits = Readings()
    exits.read((SHARED, FIRST))
    exits.decided(STOP)
    for _ in range(3):
        assert exits.read((SHARED, SECOND), (900, 901)) == [STOP]


def test_two_doubts_under_one_number_are_each_told_once() -> None:
    exits = Readings()
    exits.read((SHARED, FIRST))
    exits.decided(STOP)
    exits.read((SHARED, SECOND))
    exits.decided(RULE)
    with capture_logs() as logs:
        for _ in range(3):
            assert exits.read((900, 901)) == [STOP, RULE]
    assert [log["event"] for log in logs].count("exit_position_unrecognised") == 2


# --- le carnet et son journal -----------------------------------------------------------------------------------------


def test_a_late_line_under_a_ticket_the_journal_does_not_know_opens_the_same_exit_live_and_reread() -> None:
    """Décidée sous le ticket neuf, son écriture a manqué. Le carnet a appris depuis que ce ticket est celui de la
    première ; son journal, non. Rangée d'après la mémoire, la ligne donnerait un autre carnet à la relecture."""
    store = MemoryExitDutyStore()
    book = ExitBook(store)
    book.decide(A, SHARED, STOP, now=NOW, identifier=FIRST)
    book.adopt(ExitOpened(account_ref=A, position_ticket=900, reason=RULE, at=NOW))
    book.learn(A, [PositionNumbers(ticket=900, identifier=FIRST)])
    assert book.confirm_next(A) is not None
    assert [duty.reason for duty in book.open_duties(A)] == [STOP, RULE]
    assert ExitBook.load(store).open_duties() == book.open_duties()


def test_a_reason_is_repeated_once_to_name_the_position_and_never_again() -> None:
    """La même raison ne se réécrit que pour donner au journal l'identifiant qui lui manque."""
    store = MemoryExitDutyStore()
    book = ExitBook(store)
    book.decide(A, SHARED, STOP, now=NOW)
    naming = ReasonAdded(account_ref=A, position_ticket=SHARED, position_identifier=FIRST, reason=STOP, at=NOW)
    book._record(naming)
    with pytest.raises(ExitBookError):
        book._record(replace(naming, event_id=uuid7()))
    assert len(store.events()) == 2


# --- avant la relecture du journal ------------------------------------------------------------------------------------


def early(exits: Readings, *identifiers: int) -> list[int | None]:
    """Un processus neuf, qui lit les positions et décide avant d'avoir relu son journal. Une même raison à chaque fois.
    Rend l'identifiant de chaque ouverture écrite."""
    exits.recovery = ExitRecovery(exits.store, exits.clock, accounts=frozenset({A}))
    for identifier in identifiers:
        reader = Reader(renumbered(SHARED, identifier))
        snapshot = read_snapshot(reader, account_ref=A, clock=exits.clock, monotonic=exits.mono)
        assert not exits.recovery.positions_read(A, snapshot)
        exits.recovery.exit_decided(A, SHARED, STOP)
    assert exits.recovery.rebuild()
    return [event.position_identifier for event in exits.store.events() if isinstance(event, ExitOpened)]


@pytest.mark.parametrize("identifier", [SHARED, FIRST], ids=["ticket-egal", "ticket-change"])
def test_an_early_exit_of_the_first_is_never_passed_on_to_the_second(identifier: int) -> None:
    """L'ouverture nomme la première, même quand son identifiant égale son ticket : partie, elle ne laisse rien dû."""
    exits = Readings()
    assert early(exits, identifier) == [identifier]
    assert exits.read((SHARED, SECOND)) == [STOP]
    assert exits.read((SHARED, SECOND)) == []


@pytest.mark.parametrize("identifier", [SECOND, SHARED])
def test_two_early_decisions_under_one_number_are_two_exits(identifier: int) -> None:
    exits = Readings()
    assert early(exits, FIRST, identifier) == [FIRST, identifier]
    assert [duty.position_identifier for duty in exits.book.open_duties(A)] == [FIRST, identifier]
