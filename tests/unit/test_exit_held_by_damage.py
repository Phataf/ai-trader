"""Quelles positions une fermeture abîmée retient, et ce que l'émetteur en dit au démarrage (``ExitIssuer``).

L'alerte et le refus suivent la même règle : une position annoncée retenue ne peut pas partir, et une position qui ne
peut pas partir est annoncée. Seule exception : une fermeture jamais envoyée, qui expire en une minute.
Banc de ``test_exit_damaged_close_line``. Base en mémoire, tous les prix sont inventés.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from itertools import product
from typing import Any, cast
from uuid import uuid4

import pytest
from structlog.testing import capture_logs

from tests.unit.test_control_exit_issuance import NOTHING_DONE, POSITION, held
from tests.unit.test_exit_damaged_close_line import (
    BROKEN,
    DAMAGED,
    OTHER,
    RESTORED,
    A,
    Desk,
    Row,
    Rows,
    desk,
    told,
)
from traderia.control.exit_issuance import ExitRefusal
from traderia.control.position_identity import PositionNumbers
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import BrokerPosition
from traderia.storage.db.records import ContractStore, DamagedClose, payload_of

pytestmark = pytest.mark.unit
__all__ = ["desk"]  # le montage du banc

S = CommandStatus
WITHOUT_OUTCOME = [None, S.SENDING, S.SENT, S.UNKNOWN]
FINISHED = [S.FILLED, S.PARTIALLY_FILLED, *NOTHING_DONE]
MINE, NEIGHBOUR = held(), held(ticket=OTHER)
ELSEWHERE = held(ticket=503, symbol="EURUSD")
EVERY = (MINE, NEIGHBOUR, ELSEWHERE)


def refuse(desk: Desk, position: BrokerPosition, status: CommandStatus | None = S.UNKNOWN) -> None:
    """Le texte est intact, mais le contrat le refuse : la base ne le rend que pour la position qu'il nomme."""
    command = desk.damage(position, status)
    desk.store.damaged.clear()
    desk.store.refused = {command.command_id}


def look(desk: Desk) -> None:
    desk.issuer.look(desk.store.damaged_closes(A))


@pytest.mark.parametrize("status", WITHOUT_OUTCOME)
def test_the_position_that_the_book_noted_is_the_only_one_held(desk: Desk, status: CommandStatus | None) -> None:
    desk.damage(MINE, status)
    look(desk)
    assert desk.issuer.held_by_damage(EVERY) == {POSITION}


@pytest.mark.parametrize("status", WITHOUT_OUTCOME)
def test_without_the_note_every_position_of_its_symbol_is_held(desk: Desk, status: CommandStatus | None) -> None:
    desk.damage(MINE, status)
    desk.book.silent = True
    look(desk)
    assert desk.issuer.held_by_damage(EVERY) == {POSITION, OTHER}


@pytest.mark.parametrize("silent", [False, True], ids=["notee", "note-manquante"])
@pytest.mark.parametrize("status", [S.PENDING, *FINISHED])
def test_finished_or_never_sent_it_holds_no_position(desk: Desk, status: CommandStatus, silent: bool) -> None:
    desk.damage(MINE, status)
    desk.book.silent = silent
    look(desk)
    assert desk.issuer.held_by_damage(EVERY) == frozenset()


def test_one_damaged_close_without_outcome_among_finished_ones_is_enough(desk: Desk) -> None:
    done, lost = desk.close(MINE), desk.close(NEIGHBOUR)
    desk.outcomes.set(done, S.FILLED)
    desk.outcomes.set(lost, S.UNKNOWN)
    desk.store.damaged = {done.command_id, lost.command_id}
    look(desk)
    assert desk.issuer.held_by_damage(EVERY) == {OTHER}


def test_a_position_whose_ticket_changed_is_named_by_its_ticket_of_now(desk: Desk) -> None:
    desk.damage(MINE, S.UNKNOWN)
    look(desk)
    assert desk.issuer.held_by_damage([replace(held(ticket=777), identifier=POSITION), NEIGHBOUR]) == {777}


def test_a_number_that_the_book_shares_between_two_positions_holds_both(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Dans le doute, l'émetteur refuse les deux : l'alerte nomme les deux."""
    desk.damage(MINE, S.UNKNOWN)
    asked: list[PositionNumbers] = []

    def may_be(_ref: str, numbers: PositionNumbers, _read: frozenset[PositionNumbers]) -> frozenset[int]:
        asked.append(numbers)
        return frozenset({POSITION})

    monkeypatch.setattr(desk.book, "may_be", may_be, raising=False)
    look(desk)
    assert desk.issuer.held_by_damage([NEIGHBOUR]) == {OTHER} and len(asked) == 1


def test_nothing_damaged_asks_nothing(desk: Desk) -> None:
    desk.close(MINE)
    desk.outcomes.failing = True
    look(desk)
    assert desk.issuer.held_by_damage(EVERY) == frozenset()


def test_a_state_that_cannot_be_read_is_never_an_end(desk: Desk) -> None:
    """L'appelant garde l'alerte en cours."""
    desk.damage(MINE, S.UNKNOWN)
    look(desk)
    desk.outcomes.failing = True
    with pytest.raises(OSError, match="illisible"):
        desk.issuer.held_by_damage(EVERY)


@pytest.mark.parametrize("position", EVERY, ids=["la-sienne", "meme-symbole", "autre-symbole"])
@pytest.mark.parametrize(("status", "silent"), list(product([*WITHOUT_OUTCOME, *FINISHED], [False, True])))
def test_the_alert_and_the_refusal_never_contradict_each_other(
    desk: Desk, position: BrokerPosition, status: CommandStatus | None, silent: bool
) -> None:
    desk.damage(MINE, status)
    desk.book.silent = silent
    look(desk)
    if desk.issuer.held_by_damage([position]):
        assert desk.refused(position) is ExitRefusal.PREVIOUS_UNSETTLED and desk.signed() == 1
    else:
        assert desk.close(position, late=True).position_ticket == position.ticket


# --- au démarrage -----------------------------------------------------------------------------------------------------


def test_the_first_look_tells_every_damaged_line(desk: Desk) -> None:
    both = [desk.close(MINE), desk.close(NEIGHBOUR)]
    desk.store.damaged = {one.command_id for one in both}
    with capture_logs() as logs:
        look(desk)
    assert {line["command_id"] for line in told(logs, DAMAGED)} == {str(one.command_id) for one in both}
    assert told(logs, RESTORED) == [] and desk.issuer.damaged == {one.command_id for one in both}


def test_the_first_look_writes_the_end_when_nothing_is_damaged(desk: Desk) -> None:
    """Réparée pendant l'arrêt, une ligne n'a été vue par personne. La fin seule ne fait aucun message."""
    desk.close(MINE)
    with capture_logs() as logs:
        look(desk)
    [line] = told(logs, RESTORED)
    assert (line["account_ref"], line["log_level"]) == (A, "info") and told(logs, DAMAGED) == []


def test_only_the_first_look_writes_an_end_that_nobody_saw_begin(desk: Desk) -> None:
    look(desk)
    with capture_logs() as logs:
        look(desk)
    assert told(logs, RESTORED) == []


def test_a_later_look_sees_the_damage_then_its_repair(desk: Desk) -> None:
    look(desk)
    desk.damage(MINE, S.UNKNOWN)
    with capture_logs() as logs:
        look(desk)
        look(desk)
    assert len(told(logs, DAMAGED)) == 1
    desk.store.damaged.clear()
    with capture_logs() as logs:
        look(desk)
        look(desk)
    assert len(told(logs, RESTORED)) == 1 and desk.issuer.damaged == frozenset()


def test_a_line_found_by_a_close_before_the_first_look_ends_once(desk: Desk) -> None:
    desk.damage(MINE, S.UNKNOWN)
    desk.close(NEIGHBOUR, late=True)
    desk.store.damaged.clear()
    with capture_logs() as logs:
        look(desk)
    assert len(told(logs, RESTORED)) == 1 and desk.issuer.damaged == frozenset()


# --- un texte intact que le contrat refuse ----------------------------------------------------------------------------


def test_it_is_told_at_the_start_and_its_position_is_held(desk: Desk) -> None:
    refuse(desk, MINE)
    with capture_logs() as logs:
        look(desk)
    assert len(told(logs, DAMAGED)) == 1 and told(logs, RESTORED) == []
    assert desk.issuer.held_by_damage(EVERY) == {POSITION}


def test_a_close_of_another_position_does_not_end_it(desk: Desk) -> None:
    """Cette lecture-là ne le rend pas : son absence ne prouve rien."""
    refuse(desk, MINE)
    look(desk)
    known = desk.issuer.damaged
    with capture_logs() as logs:
        desk.close(ELSEWHERE, late=True)
        desk.close(NEIGHBOUR, late=True)
    assert told(logs, RESTORED) == [] and desk.issuer.damaged == known != frozenset()
    assert desk.issuer.held_by_damage(EVERY) == {POSITION}
    desk.store.refused.clear()
    with capture_logs() as logs:
        look(desk)
    assert len(told(logs, RESTORED)) == 1 and desk.issuer.damaged == frozenset()


def test_a_close_of_its_own_position_finds_it_before_any_look(desk: Desk) -> None:
    refuse(desk, MINE)
    assert desk.refused(MINE) is ExitRefusal.PREVIOUS_UNSETTLED
    with capture_logs() as logs:
        look(desk)
    assert logs == [] and desk.issuer.held_by_damage(EVERY) == {POSITION}


@pytest.mark.parametrize("position", EVERY, ids=["la-sienne", "meme-symbole", "autre-symbole"])
@pytest.mark.parametrize(("status", "silent"), list(product([*WITHOUT_OUTCOME, *FINISHED], [False, True])))
def test_there_too_the_alert_and_the_refusal_agree(
    desk: Desk, position: BrokerPosition, status: CommandStatus | None, silent: bool
) -> None:
    refuse(desk, MINE, status)
    desk.book.silent = silent
    look(desk)
    if desk.issuer.held_by_damage([position]):
        assert desk.refused(position) is ExitRefusal.PREVIOUS_UNSETTLED and desk.signed() == 1
    else:
        assert desk.close(position, late=True).position_ticket == position.ticket


# --- les deux lectures de la base -------------------------------------------------------------------------------------


class Base:
    """Un moteur dont la seule requête rend ces lignes."""

    def __init__(self, rows: Rows) -> None:
        self._rows = rows

    @contextmanager
    def connect(self) -> Iterator[Rows]:
        yield self._rows


@pytest.mark.parametrize("how", list(BROKEN))
def test_both_readings_judge_a_line_alike(desk: Desk, how: str) -> None:
    signed = desk.close(MINE)
    broken = signed.model_copy(update={"command_id": uuid4()})
    rows = Rows(Row(broken, **BROKEN[how](payload_of(broken)[0])), Row(signed))
    store = ContractStore(cast(Any, Base(rows)))
    [found] = store.damaged_closes(A)
    [same] = [
        one for one in store.position_closes(A, POSITION, connection=cast(Any, rows)) if isinstance(one, DamagedClose)
    ]
    assert found == same and found.command_id == broken.command_id
    # le seul texte intact de la liste : lui seul échappe à la lecture faite pour une autre position
    assert found.only_from_its_position is same.only_from_its_position is (how == "contrat refusé")
