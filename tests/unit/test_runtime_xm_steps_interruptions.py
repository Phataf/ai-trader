"""Une étape ou un contrôle d'entrée qui rencontre un terminal, une base ou un bail perdu le dit à la boucle.

Et une recherche de numéros en échec, ou partielle, laisse les entrées fermées et la reprise ouverte.
"""

from __future__ import annotations

from uuid import uuid4

import pytest
from sqlalchemy.exc import OperationalError

from tests.unit.test_runtime_xm_steps import Case, Running
from traderia.control_service.loop import Intake
from traderia.control_service.xm_loop import BaseLostError, Halt, ServiceHaltError, TerminalLostError, XmState
from traderia.core.ports import BrokerDisconnectedError
from traderia.runtime.xm_checks import EntryCheck
from traderia.runtime.xm_steps import StepDoubt
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

LINK = BrokerDisconnectedError("liaison")


def base_gone() -> OperationalError:
    return OperationalError("requête", {}, Exception("liaison"), connection_invalidated=True)


@pytest.fixture
def case() -> Case:
    return Case()


# --- avant une entrée -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("check", EntryCheck)
def test_a_terminal_lost_during_a_check_interrupts_the_pass(case: Case, check: EntryCheck) -> None:
    case.ready()
    case.fails[check.value] = LINK
    with pytest.raises(TerminalLostError):
        case.steps.entry_doubts()


def test_a_lost_base_or_a_lease_taken_during_a_check_goes_up_too(case: Case) -> None:
    case.ready()
    case.fails[EntryCheck.REGISTER.value] = base_gone()
    with pytest.raises(BaseLostError):
        case.steps.entry_doubts()
    case.fails[EntryCheck.REGISTER.value], case.taken = CommandJournalError("refusée"), True
    with pytest.raises(ServiceHaltError) as caught:
        case.steps.entry_doubts()
    assert caught.value.reason is Halt.LEASE_TAKEN


@pytest.mark.parametrize(("error", "expected"), [(LINK, TerminalLostError), (base_gone(), BaseLostError)])
def test_an_intent_that_meets_a_cut_interrupts_the_pass(
    case: Case, error: Exception, expected: type[Exception]
) -> None:
    case.fails["take"] = error
    with pytest.raises(expected):
        case.steps.take_intent()
    assert case.calls == ["take"]


@pytest.mark.parametrize("where", [EntryCheck.MARKET.value, "take"])
def test_the_loop_proves_the_account_again_after_it(case: Case, where: str) -> None:
    """Un simple refus laisserait la suite du passage croire un terminal qui n'est peut-être plus le même."""
    running = Running(case)
    assert running.passes(3) is XmState.OPEN
    case.intents = [Intake.TAKEN]
    case.fails[where] = LINK
    assert running.passes(1) is XmState.RESUMING
    case.fails.clear()
    case.calls.clear()
    assert running.passes(2) is XmState.OPEN
    assert "account" in case.calls and case.calls.index("account") < case.calls.index("take")


# --- les numéros d'ordre ----------------------------------------------------------------------------------------------


def test_a_failed_search_closes_the_entries(case: Case) -> None:
    """Une recherche d'avant ne prouve plus rien : une entrée a pu perdre son numéro depuis."""
    running = Running(case)
    assert running.passes(3) is XmState.OPEN
    case.fails["numbers"] = CommandJournalError("lente")
    case.intents = [Intake.TAKEN]
    case.calls.clear()
    assert running.passes(2) is XmState.EXITS_ONLY
    assert "take" not in case.calls
    assert StepDoubt.NUMBER_MISSING in case.steps.entry_doubts()
    del case.fails["numbers"]
    assert running.passes(2) is XmState.OPEN


def test_the_recovery_is_not_over_after_a_partial_search(case: Case) -> None:
    """Le courtier n'a pas été lu, ou un numéro trouvé n'a pas pu s'écrire."""
    case.numberless, case.answers["numbers"] = frozenset({uuid4()}), False
    assert not case.steps.find_missing_numbers()
    running = Running(case)
    assert running.passes(4) is XmState.RESUMING
    del case.answers["numbers"]
    assert running.passes(2) is XmState.EXITS_ONLY  # lu en entier : il manque encore
    case.numberless = frozenset()
    assert running.passes(2) is XmState.OPEN
