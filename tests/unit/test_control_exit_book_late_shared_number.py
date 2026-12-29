"""Deux positions sous le même ticket : une ligne tardive ne s'ignore que si c'est bien **sa** sortie qui est finie.

Suite de ``test_control_exit_book_late_lines``. Une ligne qui nomme une autre position que la sortie finie parle d'une
sortie jamais ouverte : le carnet est refusé, comme pour tout autre défaut. L'ignorer cacherait une fermeture due.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import timedelta
from uuid import uuid4

import pytest

from tests.factories import NOW
from tests.unit.test_control_exit_book_late_lines import DUE, FINISHED, HERE, LATE, R, done, due, opened, reread
from traderia.control.exit_book import CommandIssued, ExitEvent, ReasonAdded

pytestmark = pytest.mark.unit

MINE, OTHER = 100, 200
"""Identifiants de deux positions, ouvertes l'une après l'autre sous le ticket ``FINISHED``."""


def _reason(identifier: int | None) -> ExitEvent:
    return ReasonAdded(
        account_ref=HERE, position_ticket=FINISHED, reason=R.HOLDING_RULE, at=LATE, position_identifier=identifier
    )


def _note(identifier: int | None) -> ExitEvent:
    return CommandIssued(
        account_ref=HERE,
        position_ticket=FINISHED,
        command_id=uuid4(),
        expires_at=LATE,
        at=LATE,
        position_identifier=identifier,
    )


def _end(identifier: int | None) -> ExitEvent:
    return replace(done(FINISHED, read_at=LATE), position_identifier=identifier)


KINDS = [pytest.param(_reason, id="raison"), pytest.param(_note, id="note"), pytest.param(_end, id="fin")]


def _finished_exit() -> tuple[ExitEvent, ...]:
    ended = done(FINISHED, read_at=NOW + timedelta(seconds=10))
    return replace(opened(FINISHED), position_identifier=MINE), replace(ended, position_identifier=MINE)


@pytest.mark.parametrize("late", KINDS)
def test_a_late_line_that_names_another_position_refuses_the_book(late: Callable[[int | None], ExitEvent]) -> None:
    recovery = reread(opened(DUE), *_finished_exit(), late(OTHER))
    assert not recovery.rebuild()
    assert due(recovery) is None


@pytest.mark.parametrize("named", [pytest.param(MINE, id="la-meme"), pytest.param(None, id="sans-identifiant")])
@pytest.mark.parametrize("late", KINDS)
def test_a_late_line_of_the_finished_position_holds_nothing(
    late: Callable[[int | None], ExitEvent], named: int | None
) -> None:
    """Un programme plus ancien n'écrivait pas l'identifiant : sa ligne se range d'après le ticket, comme avant."""
    recovery = reread(opened(DUE), *_finished_exit(), late(named))
    assert recovery.rebuild()
    assert due(recovery) == {DUE}


def test_the_end_of_the_other_position_counts_even_after_the_clock_was_set_back() -> None:
    """Sa preuve paraît plus vieille que son ouverture. Aucune sortie d'avant n'est finie pour **elle** : la fin compte.
    Celle de la première position, sous le même ticket, n'y change rien."""
    second = replace(opened(FINISHED, at=NOW + timedelta(seconds=30)), position_identifier=OTHER)
    ended = replace(done(FINISHED, read_at=NOW + timedelta(seconds=20)), position_identifier=OTHER)
    recovery = reread(opened(DUE), *_finished_exit(), second, ended)
    assert recovery.rebuild()
    assert due(recovery) == {DUE}
