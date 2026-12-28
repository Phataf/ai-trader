"""Ce que les étapes disent avant toute lecture, sans décision, à la fin d'un arrêt et pendant une longue coupure
(``runtime.xm_steps``).

Vrais : la boucle, ses étapes et ses sorties. Fictifs : le courtier, la base et la passerelle.
"""

from __future__ import annotations

from dataclasses import replace
from uuid import uuid4

import pytest
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from tests.unit.test_mt5_reconcile import position
from tests.unit.test_runtime_xm_steps import Case, Running
from traderia.control_service.xm_loop import BaseLostError, Ended, EndKind, Halt, ServiceHaltError, XmState
from traderia.mt5.attested_positions import UnprovenReadingError
from traderia.mt5.xm_settling import OutcomesRead
from traderia.runtime.xm_steps import StepDoubt
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

RENAMED = replace(position(11), ticket=12)  # la même position, sous un nouveau numéro


def base_gone() -> OperationalError:
    return OperationalError("requête", {}, Exception("liaison"), connection_invalidated=True)


@pytest.fixture
def case() -> Case:
    return Case()


def locks_in_a_long_outage(case: Case, running: Running, *, step: str) -> int:
    """Combien de fois l'arrêt « tout fermer » est posé en dix-sept minutes sans base."""
    case.fails[step] = BaseLostError("liaison")
    for _ in range(17):
        case.bench.later(60)
        running.loop.run_once()
    return case.bench.locks


# --- avant toute lecture, puis sans décision --------------------------------------------------------------------------


def test_before_anything_is_read_every_step_is_a_doubt(case: Case) -> None:
    assert {doubt.value for doubt in StepDoubt} <= set(case.steps.entry_doubts())


def test_the_watch_says_when_no_exit_could_be_decided(case: Case) -> None:
    running = Running(case)
    with capture_logs() as logs:
        running.passes(35)
        case.bench.read_error = UnprovenReadingError("doute")
        running.passes(65)
    seen = [log["exits_decided"] for log in logs if log["event"] == "exit_alert.watching"]
    assert (seen[1], seen[-1]) == (True, False)


# --- la fin d'un arrêt ------------------------------------------------------------------------------------------------


def test_a_lost_base_or_a_lease_taken_is_not_a_mere_doubt_on_what_is_left(case: Case) -> None:
    assert case.read()
    case.states.error = base_gone()
    with pytest.raises(BaseLostError):
        case.steps.left()
    case.states.error, case.taken = CommandJournalError("refusée"), True
    with pytest.raises(ServiceHaltError) as caught:
        case.steps.left()
    assert caught.value.reason is Halt.LEASE_TAKEN


def test_the_loop_counts_the_outage_from_there(case: Case) -> None:
    running = Running(case)
    assert running.passes(3) is XmState.OPEN
    running.loop.request_stop()
    case.states.error = base_gone()
    assert running.passes(1) is XmState.BASE_LOST
    assert running.loop.view.ended is None


@pytest.mark.parametrize("named", [11, 12])
def test_a_position_left_open_is_known_by_both_its_numbers(case: Case, named: int) -> None:
    """Le propriétaire a pu la nommer avant que le courtier lui donne un autre numéro."""
    case.bench.held = (RENAMED,)
    running = Running(case)
    running.passes(3)
    left = case.steps.left()
    assert left is not None and left.positions == (frozenset({11, 12}),)
    running.loop.allow_left_open(frozenset({named}))
    running.loop.request_stop()
    running.passes(1)
    assert running.loop.view.ended == Ended(kind=EndKind.POSITIONS_LEFT)


# --- les longues coupures ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("doubt", "locks"), [("aucun", 0), ("numero", 1), ("issue", 1)])
def test_an_account_with_an_entry_in_doubt_is_not_believed_empty(case: Case, doubt: str, locks: int) -> None:
    """Un ordre a pu s'exécuter : la règle des longues coupures doit compter pour lui."""
    case.bench.held = ()
    running = Running(case)
    assert running.passes(8) is XmState.OPEN
    if doubt == "numero":
        case.numberless = frozenset({uuid4()})
    if doubt == "issue":
        case.outcomes_read = OutcomesRead(settled=False)
    running.passes(2)
    assert locks_in_a_long_outage(case, running, step="lease_beat") == locks


def test_an_outage_before_the_account_is_proven_closes_nothing(case: Case) -> None:
    """Rien ne dit encore de quel compte il s'agit."""
    assert locks_in_a_long_outage(case, Running(case), step="acquire") == 0


def test_the_same_outage_counts_once_the_account_is_proven(case: Case) -> None:
    running = Running(case)
    running.passes(1)
    assert locks_in_a_long_outage(case, running, step="lease_beat") == 1
