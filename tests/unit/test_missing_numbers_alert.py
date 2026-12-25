"""Une entrée exécutée dont le numéro d'ordre manque retient toutes les entrées du compte, sans limite de durée.
``missing_numbers.not_found`` ne le dit qu'une fois : la même règle que pour une issue jamais prouvée le répète, et en
dit la fin. Dans la vraie boucle d'un compte XM ; le courtier et la base sont fictifs."""

from __future__ import annotations

from collections.abc import MutableMapping, Sequence
from typing import Any
from uuid import uuid4

import pytest
from structlog.testing import capture_logs

from tests.unit.test_runtime_xm_steps import Case, Running
from traderia.control_service.repeated_alerts import REPEAT
from traderia.control_service.unproven_outcomes import HELD, NUMBERLESS_HELD, NUMBERLESS_OVER, WAIT
from traderia.control_service.xm_loop import BaseLostError, XmState
from traderia.mt5.xm_settling import OutcomesRead
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

PASS = 2
MINUTE, AGAIN = int(WAIT.total_seconds()) // PASS, int(REPEAT.total_seconds()) // PASS  # en passages

type Lines = Sequence[MutableMapping[str, Any]]


def said(lines: Lines, event: str) -> int:
    return sum(line["event"] == event for line in lines)


@pytest.fixture
def running() -> Running:
    """Les entrées sont ouvertes, puis deux entrées exécutées restent sans numéro. Aucune sortie n'est due."""
    started = Running(Case())
    assert started.passes(3) is XmState.OPEN
    started.case.numberless = frozenset({uuid4(), uuid4()})
    return started


def test_the_loop_repeats_it_while_the_entries_wait_and_says_the_end(running: Running) -> None:
    with capture_logs() as lines:
        running.passes(MINUTE)
        assert said(lines, NUMBERLESS_HELD) == 0
        running.passes(1)
        (line,) = (one for one in lines if one["event"] == NUMBERLESS_HELD)
        assert (line["log_level"], line["commands"], line["kinds"]) == ("critical", 2, {"ENTRY": 2})
        running.passes(AGAIN)
        assert said(lines, NUMBERLESS_HELD) == 2 and said(lines, NUMBERLESS_OVER) == 0
        running.case.numberless = frozenset()
        assert running.passes(2) is XmState.OPEN
    assert said(lines, NUMBERLESS_OVER) == 1


def test_a_search_that_fails_neither_ends_it_nor_hides_it(running: Running) -> None:
    running.passes(MINUTE + 1)
    running.case.fails["numbers"] = CommandJournalError("lente")
    with capture_logs() as lines:
        running.passes(AGAIN)
    assert said(lines, NUMBERLESS_HELD) == 1 and said(lines, NUMBERLESS_OVER) == 0


def test_a_search_left_unfinished_does_not_end_it(running: Running) -> None:
    """Rien de trouvé, mais le courtier n'a pas été lu en entier."""
    running.passes(MINUTE + 1)
    running.case.numberless, running.case.answers["numbers"] = frozenset(), False
    with capture_logs() as lines:
        running.passes(AGAIN)
    assert said(lines, NUMBERLESS_HELD) == 1 and said(lines, NUMBERLESS_OVER) == 0


def test_it_is_still_said_while_the_base_is_lost(running: Running) -> None:
    running.passes(MINUTE + 1)
    running.case.fails["lease_beat"] = BaseLostError("liaison")
    with capture_logs() as lines:
        assert running.passes(AGAIN) is XmState.BASE_LOST
    assert said(lines, NUMBERLESS_HELD) == 1 and said(lines, NUMBERLESS_OVER) == 0


def test_the_two_causes_have_their_own_lines(running: Running) -> None:
    """La fin de l'une ne finit pas l'autre."""
    running.case.outcomes_read = OutcomesRead(settled=False, unproven=("CLOSE",))
    with capture_logs() as lines:
        running.passes(MINUTE + 1)
        assert (said(lines, HELD), said(lines, NUMBERLESS_HELD)) == (1, 1)
        running.case.outcomes_read = OutcomesRead(settled=True)
        assert running.passes(2) is not XmState.OPEN
    assert said(lines, NUMBERLESS_OVER) == 0
