"""Les étapes assemblées d'un compte XM (``runtime.xm_steps``), et la vraie boucle posée dessus.

Vrais : la boucle, les sorties (``xm_exits``) avec leur carnet, et le tri des pannes. Fictifs : le courtier, la base, la
passerelle et chaque contrôle d'entrée. Rien ne peut partir vers un courtier : l'envoi est une liste.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from uuid import UUID, uuid4

import pytest

from tests.unit.test_mt5_reconcile import order, position
from tests.unit.test_runtime_command_journal import States, state
from tests.unit.test_runtime_xm_exits import BARE, BY_HAND, A
from tests.unit.test_runtime_xm_exits import Bench as ExitBench
from traderia.control_service.exit_alerts import WaitCause
from traderia.control_service.loop import Intake
from traderia.control_service.unproven_outcomes import NUMBERLESS_HELD, NUMBERLESS_OVER, UnprovenOutcomes
from traderia.control_service.xm_loop import (
    BaseLostError,
    ExitAct,
    Halt,
    ServiceHaltError,
    TerminalLostError,
    XmAccountLoop,
    XmLoopSettings,
    XmState,
    XmSteps,
)
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import BrokerDisconnectedError, BrokerPosition
from traderia.mt5.attested_positions import UnprovenReadingError
from traderia.mt5.errors import AccountVerificationError
from traderia.mt5.missing_numbers import NumberSearch
from traderia.mt5.xm_settling import OutcomesRead
from traderia.runtime.xm_checks import EntryCheck, EntryChecks
from traderia.runtime.xm_exits import ExitDoubt
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_steps import StepDoubt, XmAccountSteps, XmStepParts
from traderia.storage.db.budget import LeaseError
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

S = CommandStatus


class Case:
    """Toutes les pièces sont en bon état ; un essai en abîme une. ``fails`` : ce que lève chacune, par son nom."""

    def __init__(self) -> None:
        self.bench = ExitBench()
        self.fails: dict[str, Exception] = {}
        self.answers: dict[str, bool] = {}
        self.calls: list[str] = []
        self.generation: int | None = None
        self.taken = False
        self.exits_open = self.entries_open = False
        self.numberless: frozenset[UUID] = frozenset()
        self.reasons: dict[EntryCheck, tuple[str, ...]] = {}
        self.intents: list[Intake] = []
        self.outcomes_read = OutcomesRead(settled=True)
        self.states = States()
        self.briefs = 0
        self.snapshot_late = False
        failures = XmFailures(account_ref=A, lease_taken=lambda: self.taken)
        self.checks = EntryChecks(
            {check: self.checking(check) for check in EntryCheck}, account_ref=A, failures=failures
        )
        self.parts = XmStepParts(
            lease=self,
            verify_account=lambda: self.say("account"),
            gateway=self,
            sweep=lambda: self.say("sweep"),
            book=lambda: self.say("book"),
            mandate=lambda: self.say("mandate"),
            exits=self.bench.exits,
            numbers=Numbers(self),
            outcomes=Outcomes(self),
            unproven=UnprovenOutcomes(account_ref=A, monotonic=self.bench.monotonic),
            numberless=UnprovenOutcomes(
                account_ref=A, monotonic=self.bench.monotonic, held=NUMBERLESS_HELD, over=NUMBERLESS_OVER
            ),
            brief=self.brief,
            register=lambda: self.say("register"),
            market=lambda: self.say("market"),
            integrity=lambda: self.say("integrity"),
            checks=self.checks,
            intents=self,
            snapshot=self.photograph,
            beat=lambda beaten: self.say(f"beat:{beaten.value}"),
            states=self.states,
            failures=failures,
        )
        self.steps = XmAccountSteps(self.parts, account_ref=A)

    def say(self, what: str) -> bool:
        self.calls.append(what)
        if what in self.fails:
            raise self.fails[what]
        return self.answers.get(what, True)

    def checking(self, check: EntryCheck) -> Callable[[], tuple[str, ...]]:
        def checked() -> tuple[str, ...]:
            self.say(check.value)
            if check is EntryCheck.SNAPSHOT and self.snapshot_late:
                return ("SNAPSHOT_LATE",)
            return self.reasons.get(check, ())

        return checked

    def photograph(self) -> bool:
        """En retard d'un passage à l'autre, tant qu'elle n'est pas écrite."""
        self.snapshot_late = not self.say("snapshot")
        return not self.snapshot_late

    @contextmanager
    def brief(self) -> Iterator[None]:
        self.briefs += 1
        yield

    # --- bail

    def acquire(self) -> int:
        self.say("acquire")
        self.generation = 1
        return self.generation

    def heartbeat(self) -> None:
        self.say("lease_beat")

    # --- passerelle

    def rebuild(self) -> bool:
        self.exits_open = self.say("rebuild")
        return self.exits_open

    def open_entries(self) -> bool:
        self.entries_open = self.exits_open and self.say("open_entries")
        return self.entries_open

    # --- intentions

    def take(self) -> Intake:
        self.say("take")
        return self.intents.pop(0) if self.intents else Intake.EMPTY

    # --- les gestes

    def ready(self) -> None:
        """Une reprise entière, étape par étape : plus aucun doute ne reste."""
        steps = self.steps
        done = [
            steps.prove_lease(),
            steps.prove_account(),
            steps.rebuild(),
            steps.sweep(),
            steps.reload(),
            self.read(),
            steps.find_missing_numbers(),
            steps.decide_exits(),
            steps.settle_doubtful_positions(),
            steps.settle_unknown(),
        ]
        assert all(done)
        assert steps.entry_doubts() == ()
        self.calls.clear()

    def read(self) -> bool:
        self.bench.later(2)
        return self.steps.read_positions()


class Numbers:
    def __init__(self, case: Case) -> None:
        self._case = case

    def run(self) -> NumberSearch:
        return NumberSearch(left=self._case.numberless, whole=self._case.say("numbers"))


class Outcomes:
    """``fails["outcomes"]`` : le journal ne dit pas quelles commandes attendent. ``read`` : le reste."""

    def __init__(self, case: Case) -> None:
        self._case = case

    def run(self) -> OutcomesRead:
        self._case.say("outcomes")
        return self._case.outcomes_read


@pytest.fixture
def case() -> Case:
    return Case()


# --- le bail et le compte ---------------------------------------------------------------------------------------------


def test_the_lease_is_taken_once_then_kept_alive(case: Case) -> None:
    assert case.steps.prove_lease() and case.steps.prove_lease()
    assert case.calls == ["acquire", "lease_beat"]


def test_a_lease_not_yet_free_is_a_failure_and_stops_nothing(case: Case) -> None:
    """Au lancement, celui du programme précédent n'est pas encore périmé."""
    case.fails["acquire"] = LeaseError("tenu")
    assert not case.steps.prove_lease()


def test_a_lease_taken_by_another_stops_everything(case: Case) -> None:
    assert case.steps.prove_lease()
    case.fails["lease_beat"], case.taken = LeaseError("perdu"), True
    with pytest.raises(ServiceHaltError) as halted:
        case.steps.prove_lease()
    assert halted.value.reason is Halt.LEASE_TAKEN


def test_another_account_stops_everything(case: Case) -> None:
    case.fails["account"] = AccountVerificationError(("autre compte",))
    with pytest.raises(ServiceHaltError) as halted:
        case.steps.prove_account()
    assert halted.value.reason is Halt.OTHER_ACCOUNT


def test_the_first_step_of_a_pass_forgets_the_reading_before(case: Case) -> None:
    case.ready()
    assert case.steps.prove_lease()
    doubts = case.steps.entry_doubts()
    assert ExitDoubt.POSITIONS_UNREAD in doubts and StepDoubt.OUTCOME_UNKNOWN in doubts


# --- un échec, un doute, une interruption -----------------------------------------------------------------------------

STEPS: dict[str, Callable[[XmAccountSteps], bool]] = {
    "rebuild": XmAccountSteps.rebuild,
    "sweep": XmAccountSteps.sweep,
    "book": XmAccountSteps.reload,
    "numbers": XmAccountSteps.find_missing_numbers,
    "outcomes": XmAccountSteps.settle_unknown,
    "register": XmAccountSteps.refresh_register,
    "market": XmAccountSteps.read_market,
    "integrity": XmAccountSteps.check_integrity,
    "snapshot": XmAccountSteps.write_snapshot,
    "beat:OPEN": lambda steps: steps.beat(XmState.OPEN),
}


@pytest.mark.parametrize("what", STEPS)
def test_a_known_failure_fails_its_step_only(case: Case, what: str) -> None:
    case.ready()
    case.fails[what] = CommandJournalError("lente")
    assert not STEPS[what](case.steps)


@pytest.mark.parametrize("what", STEPS)
def test_a_lost_terminal_interrupts_the_pass(case: Case, what: str) -> None:
    case.ready()
    case.fails[what] = BrokerDisconnectedError("liaison")
    with pytest.raises(TerminalLostError):
        STEPS[what](case.steps)


@pytest.mark.parametrize("what", STEPS)
def test_a_defect_is_never_hidden(case: Case, what: str) -> None:
    case.ready()
    case.fails[what] = KeyError("défaut")
    with pytest.raises(KeyError):
        STEPS[what](case.steps)


def test_an_unread_mandate_is_a_doubt_and_is_read_again_at_the_next_pass(case: Case) -> None:
    case.ready()
    case.fails["mandate"] = CommandJournalError("lente")
    assert case.steps.reload()
    assert StepDoubt.MANDATE_UNREAD in case.steps.entry_doubts()
    del case.fails["mandate"]
    assert case.steps.decide_exits()
    assert StepDoubt.MANDATE_UNREAD not in case.steps.entry_doubts()


def test_the_mandate_is_read_again_at_every_pass(case: Case) -> None:
    running = Running(case)
    running.passes(3)
    case.calls.clear()
    running.passes(5)
    assert case.calls.count("mandate") == 5


def test_a_missing_number_is_a_doubt_not_a_failure(case: Case) -> None:
    case.ready()
    case.numberless = frozenset({uuid4()})
    assert case.steps.find_missing_numbers()
    assert case.steps.entry_doubts() == (StepDoubt.NUMBER_MISSING,)


def test_an_entry_of_the_pass_can_lose_its_number(case: Case) -> None:
    """Il se cherche aussi après la relecture des issues, pas seulement à la reprise."""
    case.ready()
    case.numberless = frozenset({uuid4()})
    assert case.steps.settle_unknown()
    assert StepDoubt.NUMBER_MISSING in case.steps.entry_doubts()


# --- les issues inconnues ---------------------------------------------------------------------------------------------


def test_an_outcome_still_unknown_is_a_doubt_not_a_failure(case: Case) -> None:
    case.ready()
    case.outcomes_read = OutcomesRead(settled=False)
    assert case.steps.settle_unknown()
    assert case.steps.entry_doubts() == (StepDoubt.OUTCOME_UNKNOWN,)


def test_the_reading_of_outcomes_waits_for_the_quota_only_briefly(case: Case) -> None:
    case.ready()
    before = case.briefs
    assert case.steps.settle_unknown()
    assert case.briefs == before + 1


@pytest.mark.parametrize(
    ("failures", "expected"),
    [
        ((CommandJournalError("une entrée illisible"),), False),
        ((CommandJournalError("une entrée illisible"), BrokerDisconnectedError("liaison")), TerminalLostError),
        ((BrokerDisconnectedError("liaison"), KeyError("défaut")), KeyError),
    ],
    ids=["connue", "terminal", "defaut"],
)
def test_the_closes_read_again_count_even_if_another_command_failed(
    case: Case, failures: tuple[Exception, ...], expected: bool | type[Exception]
) -> None:
    """Une entrée en panne ne fait pas croire qu'une fermeture n'a pas été relue."""
    case.ready()
    due = case.bench.owe()
    case.bench.answer = (True, WaitCause.PREVIOUS_UNSETTLED)
    case.bench.exits.begin()
    assert case.read() and case.steps.act_on_exit(due) is ExitAct.BLOCKED
    case.outcomes_read = OutcomesRead(settled=False, failures=failures)
    if isinstance(expected, bool):
        assert case.steps.settle_unknown() is expected
    else:
        with pytest.raises(expected):
            case.steps.settle_unknown()
    assert case.steps.act_on_exit(due) is ExitAct.WAITS
    assert "open_entries" not in case.calls


def test_a_close_not_read_again_stays_blocked(case: Case) -> None:
    case.ready()
    due = case.bench.owe()
    case.bench.answer = (True, WaitCause.PREVIOUS_UNSETTLED)
    case.outcomes_read = OutcomesRead(settled=False, unread=frozenset({uuid4()}))
    assert case.steps.settle_unknown()
    assert case.steps.act_on_exit(due) is ExitAct.BLOCKED


# --- les entrées ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("check", EntryCheck)
def test_each_check_closes_the_entries_by_itself(case: Case, check: EntryCheck) -> None:
    case.ready()
    case.reasons[check] = ("motif",)
    assert case.steps.entry_doubts() == (f"{check.value}:motif",)


@pytest.mark.parametrize("check", EntryCheck)
def test_an_unreadable_check_is_a_refusal_and_the_others_are_read(case: Case, check: EntryCheck) -> None:
    case.ready()
    case.fails[check.value] = CommandJournalError("lente")
    assert case.steps.entry_doubts() == (f"{check.value}:UNREAD",)
    assert case.calls == [one.value for one in EntryCheck]


@pytest.mark.parametrize("held", [BARE, BY_HAND], ids=["sans-stop", "etrangere"])
def test_what_the_exits_doubt_closes_the_entries_too(case: Case, held: BrokerPosition) -> None:
    case.ready()
    case.bench.held = (held,)
    assert case.read() and case.steps.decide_exits()
    assert case.steps.entry_doubts() != ()


def test_a_failed_intent_is_said_and_never_taken_again_here(case: Case) -> None:
    case.fails["take"] = CommandJournalError("lente")
    assert case.steps.take_intent() is Intake.FAILED
    assert case.calls == ["take"]


# --- ce qui reste -----------------------------------------------------------------------------------------------------


def test_nothing_is_known_to_be_left_without_a_reading(case: Case) -> None:
    assert case.steps.left() is None
    case.bench.read_error = UnprovenReadingError("doute")
    assert not case.read()
    assert case.steps.left() is None


def test_what_is_left_names_positions_orders_and_open_entries(case: Case) -> None:
    prepared, unknown, filled = (state(status, kind="order") for status in (S.PENDING, S.UNKNOWN, S.FILLED))
    closes = state(S.UNKNOWN, kind="management")
    case.states.states = (prepared, unknown, filled, closes)
    case.bench.held, case.bench.orders = (position(11), BY_HAND), (order(77),)
    assert case.read()
    left = case.steps.left()
    assert left is not None
    assert set(left.positions) == {frozenset({11}), frozenset({20})} and len(left.positions) == 2
    assert left.resting_orders == (77,)
    assert left.unsettled_entries == (prepared.command_id, unknown.command_id)
    assert not left.proven_flat


def test_an_unreadable_journal_never_says_that_nothing_is_left(case: Case) -> None:
    case.states.error = CommandJournalError("suite abîmée")
    case.bench.held = ()
    assert case.read()
    assert case.steps.left() is None


# --- avec la vraie boucle ---------------------------------------------------------------------------------------------


class Running:
    def __init__(self, case: Case) -> None:
        self.case = case
        steps: XmSteps = case.steps
        self.loop = XmAccountLoop(
            steps,
            account_ref=A,
            settings=XmLoopSettings(
                sweep_period=timedelta(seconds=30),
                set_aside_retry=timedelta(seconds=60),
                integrity_period=timedelta(seconds=300),
                max_intents_per_pass=3,
            ),
            clock=case.bench.clock,
            monotonic=case.bench.monotonic,
        )

    def passes(self, count: int) -> XmState:
        view = self.loop.view
        for _ in range(count):
            self.case.bench.later(2)
            view = self.loop.run_once()
        return view.state


def test_the_loop_opens_the_entries_after_a_whole_recovery(case: Case) -> None:
    case.intents = [Intake.TAKEN]
    assert Running(case).passes(3) is XmState.OPEN
    assert case.intents == []
    first = case.calls.index("take")
    assert {"acquire", "account", "rebuild", "book", "outcomes", "register"} <= set(case.calls[:first])


def test_the_loop_takes_no_intent_while_a_close_is_due(case: Case) -> None:
    running = Running(case)
    running.passes(3)
    case.bench.held = (BARE,)
    running.passes(1)
    case.calls.clear()
    running.passes(3)
    assert case.bench.due() and "take" not in case.calls


def test_the_loop_counts_an_outage_and_forgets_the_reading(case: Case) -> None:
    running = Running(case)
    running.passes(3)
    case.calls.clear()
    case.fails["lease_beat"] = BaseLostError("liaison")
    assert running.passes(1) is XmState.BASE_LOST
    assert case.steps.left() is None and "take" not in case.calls


def test_a_snapshot_not_written_closes_the_entries_of_the_next_pass(case: Case) -> None:
    """Elle s'écrit après les intentions, et la boucle oublie ses échecs d'un passage à l'autre : seul le contrôle
    d'entrée la dit au passage suivant."""
    running = Running(case)
    assert running.passes(3) is XmState.OPEN
    case.answers["snapshot"] = False
    running.passes(1)
    case.intents = [Intake.TAKEN]
    case.calls.clear()
    assert running.passes(1) is XmState.EXITS_ONLY
    assert "take" not in case.calls
    case.answers.clear()
    assert running.passes(2) is XmState.OPEN
    assert case.intents == []


def test_the_loop_leaves_the_entries_closed_without_a_mandate(case: Case) -> None:
    case.fails["mandate"] = CommandJournalError("lente")
    running = Running(case)
    assert running.passes(4) is not XmState.OPEN
    assert "take" not in case.calls
    del case.fails["mandate"]
    assert running.passes(2) is XmState.OPEN
