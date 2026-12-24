"""La levée d'un déplacement de stop quand les numéros d'une position changent (ADR 0048, amendement 2, partie A).

Le blocage dure tant qu'une position ouverte pourrait être celle que l'on croit disparue. Il finit quand chaque
position ouverte vient, preuve à l'appui, d'une autre entrée signée. Une sortie part dans tous ces cas.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from tests.stop_move_release_support import (
    ENTRIES,
    OPENED,
    OTHER_ENTRY,
    SOUGHT_ENTRY,
    TICKET,
    Entry,
    ReleaseBench,
    entered,
    opening,
    position,
)
from tests.unit.test_mt5_stop_move_releases import critical
from traderia.control.position_origin import SeenPosition

pytestmark = pytest.mark.unit

UNRECOGNISED = "stop_move_release.position_unrecognised"
BACK = "stop_move_release.position_back"
LOST_ANSWER = Entry(command_id=SOUGHT_ENTRY.command_id)


@pytest.fixture
def bench() -> ReleaseBench:
    return ReleaseBench()


def held_whatever_the_wait(bench: ReleaseBench) -> bool:
    moved = bench.lost()
    for _ in range(5):
        bench.pair()
    return not bench.released(moved) and not bench.entry_leaves() and bench.exit_leaves()


def test_each_reading_knows_the_signed_entries(bench: ReleaseBench) -> None:
    """Sans elles, l'ordre d'ouverture d'une position inconnue ne se relirait jamais."""
    bench.lost()
    bench.pair()
    assert set(bench.terminal.given) == {ENTRIES}


def test_a_new_ticket_keeps_the_entries_closed(bench: ReleaseBench) -> None:
    bench.terminal.renumbered = [position(900, TICKET)]
    assert held_whatever_the_wait(bench)


def test_a_ticket_changed_twice_keeps_the_entries_closed(bench: ReleaseBench) -> None:
    moved = bench.lost()
    for ticket in (900, 901):
        bench.terminal.renumbered = [position(ticket, TICKET)]
        bench.pair()
    assert not bench.released(moved)
    assert not bench.entry_leaves()


def test_both_numbers_changed_without_a_comment_is_unknown_and_told_once(bench: ReleaseBench) -> None:
    moved = bench.lost()
    bench.terminal.renumbered = [position(900)]
    bench.pass_time(1)
    assert critical(bench, bench.releases.run) == [UNRECOGNISED]
    assert critical(bench, bench.pair) == []
    assert not bench.released(moved)
    assert not bench.entry_leaves()
    assert bench.exit_leaves()


@pytest.mark.parametrize("known", [True, False], ids=["reponse-connue", "reponse-perdue"])
@pytest.mark.parametrize(
    "seen",
    [
        position(900, comment=SOUGHT_ENTRY.comment),
        position(900, opened_by=opening(900, SOUGHT_ENTRY)),
    ],
    ids=["sur-la-position", "sur-l-ordre"],
)
def test_both_numbers_changed_but_our_comment_stays(bench: ReleaseBench, seen: SeenPosition, known: bool) -> None:
    bench.base.signed = (SOUGHT_ENTRY if known else LOST_ANSWER, OTHER_ENTRY)
    bench.terminal.renumbered = [seen]
    assert held_whatever_the_wait(bench)


def test_another_position_of_the_program_does_not_hold_the_release(bench: ReleaseBench) -> None:
    moved = bench.lost()
    bench.terminal.tickets.add(OPENED)
    assert critical(bench, bench.pair) == []
    assert bench.released(moved)
    assert bench.entry_leaves()


def test_another_position_is_known_by_its_opening_order_when_the_answer_was_lost(bench: ReleaseBench) -> None:
    """Son stop s'est resserré et son volume a diminué depuis : l'ordre d'ouverture, lui, n'a pas changé."""
    lost = Entry(volume_lots=Decimal("0.03"))
    bench.base.signed = (SOUGHT_ENTRY, lost)
    bench.terminal.renumbered = [position(900, opened_by=opening(900, lost))]
    moved = bench.lost()
    bench.pair()
    assert bench.released(moved)
    assert bench.entry_leaves()


def test_a_position_opened_by_hand_holds_until_its_owner_closes_it(bench: ReleaseBench) -> None:
    moved = bench.lost()
    bench.terminal.renumbered = [position(900, opened_by=opening(900))]
    bench.pair()
    assert not bench.released(moved)
    bench.terminal.renumbered = []
    bench.pass_time(10)
    bench.releases.run()
    assert not bench.released(moved)  # une seule lecture sans elle
    bench.pass_time(10)
    bench.releases.run()
    assert bench.released(moved)
    assert bench.entry_leaves()


def test_an_unknown_position_between_two_readings_restarts_the_wait(bench: ReleaseBench) -> None:
    moved = bench.lost()
    bench.pass_time(1)
    bench.releases.run()
    bench.terminal.renumbered = [position(900)]
    bench.pass_time(10)
    bench.releases.run()
    bench.terminal.renumbered = []
    bench.pass_time(10)
    bench.releases.run()
    assert not bench.released(moved)


def test_an_entry_without_any_number_holds_while_anything_is_open(bench: ReleaseBench) -> None:
    """Sans le numéro de sa propre entrée, la position cherchée est peut-être n'importe laquelle."""
    bench.base.signed = (LOST_ANSWER, OTHER_ENTRY)
    moved = bench.lost()
    bench.terminal.tickets.add(OPENED)
    bench.pair()
    assert not bench.released(moved)
    bench.terminal.tickets.clear()
    bench.pass_time(10)
    bench.pair()
    assert bench.released(moved)


def test_unreadable_entries_prove_nothing(bench: ReleaseBench, monkeypatch: pytest.MonkeyPatch) -> None:
    def unread() -> tuple[Entry, ...]:
        raise RuntimeError("texte-interne")

    monkeypatch.setattr(bench.base, "entries", unread)
    assert held_whatever_the_wait(bench)
    bench.pass_time(10)
    assert not bench.releases.run()


# --- après une levée --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("seen", "told"),
    [
        (position(900, TICKET), [BACK]),
        (position(TICKET, 900), [BACK]),
        (position(900), [UNRECOGNISED]),
        (position(900, comment=SOUGHT_ENTRY.comment), [UNRECOGNISED]),
        (position(900, opened_by=opening(900, SOUGHT_ENTRY)), [UNRECOGNISED]),
    ],
    ids=["identifiant", "ticket", "inconnue", "commentaire", "ordre"],
)
def test_after_a_release_a_position_that_may_be_the_same_holds_the_entries(
    bench: ReleaseBench, seen: SeenPosition, told: list[str]
) -> None:
    bench.lost()
    bench.pair()
    assert bench.entry_leaves()
    bench.terminal.renumbered = [seen]
    bench.pass_time(10)
    assert critical(bench, bench.releases.run) == told
    assert not bench.entry_leaves()
    assert bench.exit_leaves()
    bench.pair()
    assert not bench.entry_leaves()  # tant qu'elle est ouverte
    bench.terminal.renumbered = []
    bench.pass_time(10)
    bench.releases.run()
    assert not bench.entry_leaves()
    bench.pass_time(10)
    bench.releases.run()
    assert bench.entry_leaves()


def test_after_a_release_a_new_position_of_the_program_holds_nothing(bench: ReleaseBench) -> None:
    bench.lost()
    bench.pair()
    bench.base.signed = (*bench.base.signed, entered(900))
    bench.terminal.tickets.add(900)
    bench.pass_time(10)
    assert critical(bench, bench.releases.run) == []
    assert bench.entry_leaves()


def test_after_a_restart_an_unknown_position_keeps_the_entries_held(bench: ReleaseBench) -> None:
    bench.lost()
    bench.pair()
    bench.restart()
    bench.terminal.renumbered = [position(900)]
    for _ in range(5):
        bench.pair()
    assert not bench.entry_leaves()
    assert bench.exit_leaves()


def test_a_second_unknown_position_is_told_too(bench: ReleaseBench) -> None:
    bench.lost()
    bench.terminal.renumbered = [position(900)]
    bench.pair()
    bench.terminal.renumbered.append(position(901))
    bench.pass_time(10)
    assert critical(bench, bench.releases.run) == [UNRECOGNISED]


def test_an_account_without_a_waiting_command_never_judges_a_position(bench: ReleaseBench) -> None:
    bench.terminal.renumbered = [position(900)]
    assert critical(bench, bench.pair) == []
    assert bench.entry_leaves()
