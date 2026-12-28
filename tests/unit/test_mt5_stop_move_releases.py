"""Un déplacement de stop sans issue cesse de bloquer les entrées quand sa position a disparu (ADR 0048, amendement 1).

Deux lectures valables à 10 secondes, écrites en base : une entrée part, et la commande reste ``UNKNOWN``. Au moindre
doute, rien n'est levé. La levée ne libère que les entrées : aucun second déplacement de stop ne part sur cette
position. Si elle reparaît, toutes les entrées du compte attendent deux nouvelles lectures. **Une sortie part dans tous
ces cas.** La base est ici un double ; ses refus réels se prouvent sur PostgreSQL.
"""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.stop_move_release_support import TICKET, ReleaseBench
from traderia.core.contracts.enums import CommandStatus, ManagementAction
from traderia.mt5.gateway import AccountGateway

pytestmark = pytest.mark.unit

S = CommandStatus
M = ManagementAction
OTHERS = [M.CLOSE, M.PARTIAL_CLOSE, M.CANCEL_PENDING]


@pytest.fixture
def bench() -> ReleaseBench:
    return ReleaseBench()


def critical(bench: ReleaseBench, act: Callable[[], object]) -> list[str]:
    with capture_logs() as logs:
        act()
    assert "texte-interne" not in str(logs)
    return [entry["event"] for entry in logs if entry["log_level"] == "critical"]


# --- la levée ---------------------------------------------------------------------------------------------------------


def test_two_valid_readings_without_the_position_free_the_entries(bench: ReleaseBench) -> None:
    moved = bench.lost()
    assert not bench.entry_leaves()
    bench.pair()
    assert bench.released(moved)
    assert bench.entry_leaves()
    assert bench.journal.states[moved.command_id] is S.UNKNOWN  # aucune issue inventée
    assert bench.audit.events[-1][1] == "order.outcome.no_longer_blocking"


def test_a_single_reading_frees_nothing(bench: ReleaseBench) -> None:
    moved = bench.lost()
    bench.pass_time(1)
    bench.releases.run()
    assert not bench.released(moved)
    assert not bench.entry_leaves()
    assert bench.exit_leaves()


@pytest.mark.parametrize(("wall", "mono"), [(9.9, 10), (10, 9.9)])
def test_nine_seconds_nine_on_either_clock_free_nothing(bench: ReleaseBench, wall: float, mono: float) -> None:
    moved = bench.lost()
    bench.pass_time(1)
    bench.releases.run()
    bench.pass_time(wall, mono=mono)
    bench.releases.run()
    assert not bench.released(moved)
    assert not bench.entry_leaves()


def test_a_reading_begun_when_the_outcome_became_unknown_does_not_count(bench: ReleaseBench) -> None:
    moved = bench.lost()
    bench.releases.run()  # au même instant
    bench.pass_time(10)
    bench.releases.run()  # la première qui compte
    assert not bench.released(moved)
    bench.pass_time(10)
    bench.releases.run()
    assert bench.released(moved)


def unproven(bench: ReleaseBench) -> None:
    bench.terminal.unproven = True
    bench.pass_time(10)
    assert not bench.releases.run()
    bench.terminal.unproven = False


def new_session(bench: ReleaseBench) -> None:
    bench.terminal.epoch += 1


def new_lease(bench: ReleaseBench) -> None:
    bench.terminal.generation += 1


def position_back(bench: ReleaseBench) -> None:
    bench.terminal.tickets.add(TICKET)
    bench.pass_time(10)
    bench.releases.run()
    bench.terminal.tickets.clear()


def link_cut_seen(bench: ReleaseBench) -> None:
    """Même session, liaison coupée puis revenue, et le service l'a vue coupée."""
    bench.terminal.connected = False
    bench.pass_time(2)
    bench.releases.run()
    bench.terminal.connected = True


@pytest.mark.parametrize(
    "doubt", [unproven, new_session, new_lease, position_back, link_cut_seen], ids=lambda doubt: doubt.__name__
)
def test_a_doubt_between_two_readings_restarts_the_wait(
    bench: ReleaseBench, doubt: Callable[[ReleaseBench], None]
) -> None:
    moved = bench.lost()
    bench.pass_time(1)
    bench.releases.run()
    doubt(bench)
    bench.pass_time(10)
    bench.releases.run()
    assert not bench.released(moved)  # la première de nouveau, malgré les 10 secondes écoulées
    assert not bench.entry_leaves()
    assert bench.exit_leaves()
    bench.pass_time(10)
    bench.releases.run()
    assert bench.released(moved)


def test_a_position_seen_by_another_reading_restarts_the_wait(bench: ReleaseBench) -> None:
    moved = bench.lost()
    bench.pass_time(1)
    bench.releases.run()
    bench.releases.seen({TICKET})  # avant toute levée
    bench.pass_time(10)
    bench.releases.run()
    assert not bench.released(moved)
    bench.releases.seen({8})  # une autre position ne change rien
    bench.pass_time(10)
    bench.releases.run()
    assert bench.released(moved)


def test_a_link_seen_cut_by_another_reading_restarts_the_wait(bench: ReleaseBench) -> None:
    moved = bench.lost()
    bench.pass_time(1)
    bench.releases.run()
    bench.releases.doubt()
    bench.pass_time(10)
    bench.releases.run()
    assert not bench.released(moved)


def test_a_position_still_open_keeps_the_entries_closed_without_end(bench: ReleaseBench) -> None:
    moved = bench.lost()
    bench.terminal.tickets.add(TICKET)
    for _ in range(50):
        bench.pair()
    assert not bench.released(moved)
    assert not bench.entry_leaves()
    assert bench.exit_leaves()


# --- ce que la levée ne libère pas ------------------------------------------------------------------------------------


@pytest.mark.parametrize("action", OTHERS)
def test_other_outcomes_are_never_released(bench: ReleaseBench, action: ManagementAction) -> None:
    lost = bench.lost(action)
    bench.pair()
    assert not bench.released(lost)
    assert not bench.entry_leaves()
    assert bench.exit_leaves()


def test_an_entry_without_an_outcome_is_never_released(bench: ReleaseBench) -> None:
    bench.lost_entry()
    bench.pair()
    assert bench.base.rows == {}
    assert not bench.entry_leaves()


@pytest.mark.parametrize("action", [M.CLOSE, M.PARTIAL_CLOSE])
def test_another_lost_command_of_the_same_position_still_blocks(bench: ReleaseBench, action: ManagementAction) -> None:
    moved = bench.lost()
    bench.lost(action)
    bench.pair()
    assert bench.released(moved)
    assert not bench.entry_leaves()


def test_a_command_still_being_sent_is_never_released(bench: ReleaseBench) -> None:
    moved = bench.lost()
    bench.journal.states[moved.command_id] = S.SENDING
    bench.pair()
    assert not bench.released(moved)
    assert not bench.entry_leaves()


def test_the_gateway_waits_for_a_command_being_sent_even_named_as_released(bench: ReleaseBench) -> None:
    moved = bench.lost()
    bench.lost(ticket=8)
    bench.pair()
    bench.gateway.open_entries()
    assert bench.gateway.entries_open
    bench.journal.states[moved.command_id] = S.SENDING
    bench.gateway.open_entries()
    assert not bench.gateway.entries_open


def test_two_stop_moves_and_only_one_released_still_block(bench: ReleaseBench) -> None:
    gone, still_open = bench.lost(ticket=TICKET), bench.lost(ticket=8)
    bench.terminal.tickets.add(8)
    bench.pair()
    assert (bench.released(gone), bench.released(still_open)) == (True, False)
    assert not bench.entry_leaves()


def test_before_the_first_look_at_the_base_every_stop_move_waits(bench: ReleaseBench) -> None:
    assert bench.releases.stop_move_unknown(8)
    bench.releases.run()
    assert not bench.releases.stop_move_unknown(8)


def test_a_stop_move_just_lost_holds_the_next_one_before_the_base_is_read_again(bench: ReleaseBench) -> None:
    bench.releases.run()
    bench.lost()
    assert not bench.stop_move_leaves()
    assert bench.stop_move_leaves(ticket=8)


@pytest.mark.parametrize("released", [False, True])
def test_a_command_never_reopened_in_the_book_still_holds_the_stop_moves(bench: ReleaseBench, released: bool) -> None:
    """L'oubli du service, après un redémarrage : la base dit quand même quelle position est en doute."""
    bench.lost()
    if released:
        bench.pair()
    bench.restart(reopened=False)
    assert not bench.stop_move_leaves()
    assert not bench.stop_move_leaves(ticket=8)  # la base n'est pas encore lue
    told = critical(bench, bench.releases.run)
    assert told == ([] if released else ["stop_move_release.not_in_book"])
    assert critical(bench, bench.releases.run) == []  # dit une fois
    assert not bench.stop_move_leaves()
    assert bench.stop_move_leaves(ticket=8)
    assert bench.exit_leaves()


@pytest.mark.parametrize("restarted", [False, True])
def test_no_other_stop_move_leaves_on_a_released_position(bench: ReleaseBench, restarted: bool) -> None:
    """La première demande, en retard, pourrait élargir le stop posé par la seconde (ADR 0045)."""
    bench.lost()
    bench.pair()
    if restarted:
        bench.restart()
        bench.pair()
    assert bench.entry_leaves()
    assert not bench.stop_move_leaves()
    assert bench.stop_move_leaves(ticket=8)
    assert bench.exit_leaves()


def test_the_same_command_stops_blocking_and_stays_an_unknown_stop_move(bench: ReleaseBench) -> None:
    bench.lost()
    assert (bench.book.blocking, bench.book.stop_move_unknown(TICKET)) == (True, True)
    bench.pair()
    assert (bench.book.blocking, bench.book.stop_move_unknown(TICKET)) == (False, True)


# --- l'écriture -------------------------------------------------------------------------------------------------------


def test_a_release_that_is_not_written_frees_nothing(bench: ReleaseBench) -> None:
    moved = bench.lost()
    bench.base.unwritable = True
    bench.pair()
    assert not bench.released(moved)
    assert not bench.entry_leaves()
    assert bench.exit_leaves()
    bench.base.unwritable = False
    bench.pass_time(10)
    bench.releases.run()
    assert bench.released(moved)
    assert bench.entry_leaves()


@pytest.mark.parametrize("restarted", [False, True])
def test_an_answer_lost_while_writing_leaves_one_release(bench: ReleaseBench, restarted: bool) -> None:
    moved = bench.lost()
    bench.base.answer_lost = True
    bench.pair()
    written = dict(bench.base.rows)
    assert bench.released(moved)
    assert not bench.entry_leaves()  # écrite, mais le processus ne le sait pas encore
    if restarted:
        bench.restart()
    bench.pass_time(10)
    bench.releases.run()  # elle est en base, mais ce passage ne l'a pas écrite : à revérifier
    assert not bench.entry_leaves()
    assert bench.exit_leaves()
    bench.pass_time(10)
    bench.releases.run()
    assert bench.base.rows == written
    assert bench.entry_leaves()


def test_an_unreadable_base_frees_nothing_and_holds_no_exit(bench: ReleaseBench) -> None:
    bench.lost()
    bench.base.unreadable = True
    bench.pair()
    assert not bench.releases.run()
    assert not bench.entry_leaves()
    assert bench.exit_leaves()


def test_a_refused_release_is_told_and_frees_nothing(bench: ReleaseBench) -> None:
    moved = bench.lost()
    bench.base.late = 6
    bench.pass_time(1)
    bench.releases.run()
    bench.pass_time(10)
    assert critical(bench, bench.releases.run) == ["stop_move_release.refused"]
    assert not bench.released(moved)
    assert not bench.entry_leaves()
    assert bench.exit_leaves()
    bench.base.late = 0
    bench.pass_time(10)
    bench.releases.run()
    assert bench.released(moved)
    assert bench.entry_leaves()


# --- la position reparaît ---------------------------------------------------------------------------------------------


def test_a_position_that_comes_back_holds_every_entry_and_is_told(bench: ReleaseBench) -> None:
    moved = bench.lost()
    bench.pair()
    bench.terminal.tickets.add(TICKET)
    bench.pass_time(10)
    assert critical(bench, bench.releases.run) == ["stop_move_release.position_back"]
    assert not bench.entry_leaves()
    assert not bench.stop_move_leaves()
    assert bench.exit_leaves()
    assert bench.released(moved)  # la ligne reste en trace


def test_a_position_seen_back_by_another_reading_holds_the_entries_at_once(bench: ReleaseBench) -> None:
    bench.lost()
    bench.pair()
    bench.releases.seen({TICKET, 8})
    assert not bench.entry_leaves()
    bench.releases.seen({8})
    assert not bench.entry_leaves()


def test_after_a_return_one_reading_is_not_enough(bench: ReleaseBench) -> None:
    bench.lost()
    bench.pair()
    bench.releases.seen({TICKET})
    bench.pass_time(10)
    bench.releases.run()
    assert not bench.entry_leaves()
    bench.pass_time(10)
    bench.releases.run()
    assert bench.entry_leaves()


def test_a_position_seen_back_forgets_the_first_reading_of_the_hold(bench: ReleaseBench) -> None:
    bench.lost()
    bench.pair()
    bench.restart()
    bench.pass_time(1)
    bench.releases.run()  # la première sans la position
    bench.releases.seen({TICKET})
    bench.pass_time(10)
    bench.releases.run()
    assert not bench.entry_leaves()
    bench.pass_time(10)
    bench.releases.run()
    assert bench.entry_leaves()


@pytest.mark.parametrize("seen_back", [False, True])
def test_after_a_restart_the_entries_wait_for_two_readings(bench: ReleaseBench, seen_back: bool) -> None:
    bench.lost()
    bench.pair()
    if seen_back:
        bench.releases.seen({TICKET})
    bench.restart()
    assert not bench.entry_leaves()  # avant toute lecture de la base
    bench.pass_time(1)
    bench.releases.run()
    assert not bench.entry_leaves()
    assert bench.exit_leaves()
    bench.pass_time(10)
    bench.releases.run()
    assert bench.entry_leaves()


def test_after_a_restart_a_position_still_there_keeps_the_entries_held(bench: ReleaseBench) -> None:
    bench.lost()
    bench.pair()
    bench.restart()
    bench.terminal.tickets.add(TICKET)
    for _ in range(5):
        bench.pair()
    assert not bench.entry_leaves()
    assert bench.exit_leaves()


def test_the_hold_needs_every_released_position_absent(bench: ReleaseBench) -> None:
    bench.lost(ticket=TICKET)
    bench.lost(ticket=8)
    bench.pair()
    bench.restart()
    bench.terminal.tickets.add(8)
    bench.pair()
    assert not bench.entry_leaves()
    bench.terminal.tickets.clear()
    bench.pass_time(10)
    bench.releases.run()
    assert not bench.entry_leaves()
    bench.pass_time(10)
    bench.releases.run()
    assert bench.entry_leaves()


# --- sans levée -------------------------------------------------------------------------------------------------------


def test_an_account_without_release_starts_after_one_look_at_the_base(bench: ReleaseBench) -> None:
    assert not bench.entry_leaves()  # la base n'est pas encore lue : peut-être une levée à revérifier
    assert bench.releases.run()
    assert bench.entry_leaves()
    assert (bench.terminal.reads, bench.terminal.probes) == (0, 0)


def test_the_terminal_is_read_every_ten_seconds_at_most(bench: ReleaseBench) -> None:
    bench.lost()
    bench.terminal.tickets.add(TICKET)
    for _ in range(100):
        bench.pass_time(1)
        bench.releases.run()
    assert bench.terminal.reads <= 11


def test_an_unreadable_list_of_releases_never_closes_the_exits(bench: ReleaseBench) -> None:
    def unread() -> frozenset[UUID]:
        raise RuntimeError("texte-interne")

    gateway = AccountGateway(
        bench.journal,
        account_ref="xm-demo-a",
        reread=lambda: None,
        book_open=lambda account_ref: True,
        entry_gate=lambda account_ref: (),
        nothing_written=lambda error: False,
        clock=bench.clock,
        released=unread,
    )
    bench.lost()
    assert gateway.rebuild()
    assert (gateway.exits_open, gateway.entries_open) == (True, False)
