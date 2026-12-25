"""Boucle d'un compte XM (ADR 0058) : l'ordre d'un passage, la reprise, les sept états, et ce qui arrête tout.

Les étapes sont factices : ces essais prouvent ce que fait la boucle, jamais ce que font la base, le terminal ou XM.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import timedelta
from typing import Any, NoReturn
from uuid import UUID, uuid4

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW
from traderia.control_service.loop import DueExit, Intake, LoopBusyError
from traderia.control_service.xm_loop import (
    BaseLostError,
    Ended,
    EndKind,
    ExitAct,
    Halt,
    Left,
    LoopEndedError,
    LoopView,
    ServiceHaltError,
    TerminalLostError,
    XmAccountLoop,
    XmLoopSettings,
    XmState,
)
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit

PASS, SWEEP, ASIDE, INTEGRITY = 2, 10, 60, 300  # secondes
FLAT = Left(positions=(), proven_flat=True, resting_orders=(), unsettled_entries=())
ENTRY = uuid4()

PROOFS = ["prove_lease", "prove_account"]
BEFORE_EXITS = ["prove_lease", "prove_account", "rebuild", "reload", "read_positions", "find_missing_numbers"]
FOR_EXITS = ["decide_exits", "settle_doubtful_positions", "settle_unknown"]
FOR_ENTRIES = ["refresh_register", "read_market", "check_integrity", "write_snapshot"]
ORDINARY = ["prove_lease", "read_positions", *FOR_EXITS, "refresh_register", "read_market"]
"""Un passage ordinaire, sans rien de dû : ni balayage, ni intégrité à ce moment-là."""


def close(ticket: int) -> DueExit:
    return DueExit(position_ticket=ticket, order_ticket=None, due_since=NOW)


def cancel(ticket: int) -> DueExit:
    return DueExit(position_ticket=None, order_ticket=ticket, due_since=NOW)


def doing(action: Callable[[], object]) -> Callable[[], bool]:
    """Une étape réussie, avec un effet."""

    def act() -> bool:
        action()
        return True

    return act


def raising(error: BaseException) -> Callable[[], NoReturn]:
    def act() -> NoReturn:
        raise error

    return act


def settings(**over: Any) -> XmLoopSettings:
    base: dict[str, Any] = {
        "sweep_period": timedelta(seconds=SWEEP),
        "set_aside_retry": timedelta(seconds=ASIDE),
        "integrity_period": timedelta(seconds=INTEGRITY),
        "max_intents_per_pass": 3,
    }
    return XmLoopSettings(**{**base, **over})


class Steps:
    """Les étapes de la boucle. ``calls`` garde l'ordre des appels qui agissent ; ``does`` change ce que fait l'une."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.does: dict[str, Callable[[], object]] = {}
        self.gateway = False  # passerelle ouverte aux sorties
        self.aside = False  # une commande mise de côté retient les entrées
        self.due: list[DueExit] = []
        self.book_read = True
        self.acts: dict[int, ExitAct | Exception] = {}
        self.doubts: tuple[str, ...] = ()
        self.intents = 0
        self.beats: list[XmState] = []
        self.remains: Left | None = FLAT
        self.outages: list[bool] = []  # compte vérifié, à chaque passage sans base
        self.whole: list[bool] = []  # passages entiers : tout a-t-il réussi ?
        self.watched: list[bool] = []  # à chaque passage : sorties nouvelles décidées ?

    def _call(self, name: str) -> bool:
        self.calls.append(name)
        act = self.does.get(name)
        return True if act is None else act() is not False

    def prove_lease(self) -> bool:
        return self._call("prove_lease")

    def prove_account(self) -> bool:
        return self._call("prove_account")

    def exits_open(self) -> bool:
        return self.gateway

    def entries_open(self) -> bool:
        if (act := self.does.get("entries_open")) is not None:
            act()
        return self.gateway and not self.aside

    def rebuild(self) -> bool:
        self.gateway = False
        self.gateway = self._call("rebuild")
        return self.gateway

    def sweep(self) -> bool:
        return self._call("sweep")

    def reload(self) -> bool:
        return self._call("reload")

    def read_positions(self) -> bool:
        return self._call("read_positions")

    def find_missing_numbers(self) -> bool:
        return self._call("find_missing_numbers")

    def due_exits(self) -> tuple[DueExit, ...] | None:
        return tuple(self.due) if self.book_read else None

    def act_on_exit(self, due: DueExit) -> ExitAct:
        ticket = due.position_ticket or due.order_ticket
        assert ticket is not None
        self._call(f"exit:{ticket}")
        act = self.acts.get(ticket, ExitAct.TRIED)
        if isinstance(act, Exception):
            raise act
        return act

    def decide_exits(self) -> bool:
        return self._call("decide_exits")

    def cancel_resting_orders(self) -> bool:
        return self._call("cancel_resting_orders")

    def settle_doubtful_positions(self) -> bool:
        return self._call("settle_doubtful_positions")

    def settle_unknown(self) -> bool:
        return self._call("settle_unknown")

    def refresh_register(self) -> bool:
        return self._call("refresh_register")

    def read_market(self) -> bool:
        return self._call("read_market")

    def check_integrity(self) -> bool:
        return self._call("check_integrity")

    def entry_doubts(self) -> tuple[str, ...]:
        return self.doubts

    def take_intent(self) -> Intake:
        if not self.intents:
            return Intake.EMPTY
        self.intents -= 1
        return Intake.TAKEN if self._call("take_intent") else Intake.FAILED

    def write_snapshot(self) -> bool:
        return self._call("write_snapshot")

    def beat(self, state: XmState) -> bool:
        self.beats.append(state)
        return self._call("beat")

    def left(self) -> Left | None:
        return self.remains if self._call("left") else None

    def while_base_lost(self, *, account_proven: bool) -> None:
        self.outages.append(account_proven)
        self._call("while_base_lost")

    def after_whole_pass(self, *, succeeded: bool) -> None:
        self.whole.append(succeeded)
        self._call("after_whole_pass")

    def watch_exits(self, *, decided: bool) -> None:
        self.watched.append(decided)
        if (act := self.does.get("watch_exits")) is not None:
            act()


class Bench:
    def __init__(self, *, intents_per_pass: int = 3) -> None:
        self.steps = Steps()
        self.clock = FixedClock(NOW)
        self.seconds = 1000.0  # horloge sans recul
        self.loop = XmAccountLoop(
            self.steps,
            account_ref="xm-demo-a",
            settings=settings(max_intents_per_pass=intents_per_pass),
            clock=self.clock,
            monotonic=lambda: self.seconds,
        )

    def wait(self, seconds: float) -> None:
        self.seconds += seconds
        self.clock.advance(int(seconds))

    def run(self) -> LoopView:
        """Un passage ; ``steps.calls`` ne garde que lui."""
        self.steps.calls.clear()
        view = self.loop.run_once()
        self.wait(PASS)
        return view

    @property
    def calls(self) -> list[str]:
        return self.steps.calls

    def exits(self) -> list[int]:
        """Numéros des sorties essayées à ce passage, dans l'ordre."""
        return [int(call.removeprefix("exit:")) for call in self.calls if call.startswith("exit:")]


@pytest.fixture
def bench() -> Bench:
    return Bench()


@pytest.fixture
def running(bench: Bench) -> Bench:
    """Reprise finie, entrées ouvertes."""
    assert bench.run().state is XmState.OPEN
    return bench


def before(calls: list[str], first: str, others: Iterable[str]) -> bool:
    return all(calls.index(first) < calls.index(other) for other in others)


# --- l'ordre d'un passage ---------------------------------------------------------------------------------------------


def test_the_first_pass_is_a_recovery_in_the_written_order(bench: Bench) -> None:
    bench.steps.due, bench.steps.intents = [close(1)], 1
    view = bench.run()
    assert bench.calls == [*BEFORE_EXITS, "exit:1", *FOR_EXITS, *FOR_ENTRIES, "beat", "after_whole_pass"]
    assert bench.steps.intents == 1  # aucune intention pendant la reprise
    assert view.state is XmState.OPEN


def test_an_ordinary_pass(running: Bench) -> None:
    running.steps.intents = 1
    running.run()
    assert running.calls == [*ORDINARY, "take_intent", "write_snapshot", "beat", "after_whole_pass"]


def test_a_new_exit_leaves_in_the_same_pass(running: Bench) -> None:
    steps = running.steps
    steps.due = [close(1)]
    steps.does["decide_exits"] = doing(lambda: steps.due.append(close(2)))
    running.run()
    assert running.exits() == [1, 2]
    assert before(running.calls, "exit:2", ["settle_doubtful_positions", "refresh_register", "read_market"])


@pytest.mark.parametrize("step", ["settle_doubtful_positions", "settle_unknown", "check_integrity"])
def test_an_exit_freed_or_decided_during_a_step_leaves_right_after(bench: Bench, step: str) -> None:
    steps = bench.steps
    steps.does[step] = doing(lambda: steps.due.append(close(7)))
    bench.run()
    assert bench.calls[bench.calls.index(step) + 1] == "exit:7"


def test_an_exit_due_between_two_intents_passes_before_the_second(running: Bench) -> None:
    steps = running.steps
    steps.intents = 2
    steps.does["take_intent"] = doing(lambda: steps.due.append(close(9)))
    steps.does["exit:9"] = doing(lambda: steps.does.pop("take_intent"))
    running.run()
    first = running.calls.index("take_intent")
    assert running.calls[first : first + 3] == ["take_intent", "exit:9", "take_intent"]


def test_an_exit_is_tried_once_in_a_pass_and_again_at_the_next(running: Bench) -> None:
    running.steps.due = [close(1)]
    running.run()
    assert running.exits() == [1]
    running.run()
    assert running.exits() == [1]


def test_an_exit_that_waits_is_tried_again_only_where_it_may_be_freed(bench: Bench) -> None:
    """Chaque essai relit le courtier : ni après la décision, ni entre deux intentions."""
    bench.steps.due, bench.steps.acts = [close(1)], {1: ExitAct.WAITS}
    view = bench.run()
    after = [bench.calls[n - 1] for n, call in enumerate(bench.calls) if call == "exit:1"]
    assert after == ["find_missing_numbers", "settle_doubtful_positions", "settle_unknown", "check_integrity"]
    assert (view.state, view.exits_examined) == (XmState.EXITS_ONLY, True)


def test_an_exit_whose_answer_is_read_again_only_waits(running: Bench) -> None:
    """L'issue de la fermeture précédente n'est pas encore relue au début du passage, puis elle l'est."""
    steps = running.steps
    steps.due, steps.acts = [close(1)], {1: ExitAct.BLOCKED}
    steps.does["settle_unknown"] = doing(lambda: steps.acts.update({1: ExitAct.WAITS}))
    view = running.run()
    assert (view.state, view.exits_examined) == (XmState.EXITS_ONLY, True)


def test_a_recovery_ends_with_an_exit_that_waits_for_a_proof(bench: Bench) -> None:
    """Relue à l'étape des issues, après les sorties : la reprise ne dure pas pour autant."""
    steps = bench.steps
    steps.due, steps.acts = [close(1)], {1: ExitAct.BLOCKED}
    steps.does["settle_unknown"] = doing(lambda: steps.acts.update({1: ExitAct.WAITS}))
    assert bench.run().state is XmState.EXITS_ONLY
    assert bench.calls[-1] == "after_whole_pass"


def test_a_waiting_exit_that_leaves_is_not_tried_again(bench: Bench) -> None:
    steps = bench.steps
    steps.due, steps.acts = [close(1)], {1: ExitAct.WAITS}
    steps.does["settle_doubtful_positions"] = doing(lambda: steps.acts.pop(1))
    bench.run()
    assert bench.exits() == [1, 1]


def test_intents_stop_at_the_limit() -> None:
    bench = Bench(intents_per_pass=2)
    bench.run()
    bench.steps.intents = 5
    bench.run()
    assert (bench.calls.count("take_intent"), bench.steps.intents) == (2, 3)


# --- rien ne retient une sortie ---------------------------------------------------------------------------------------

LATER = ["decide_exits", "settle_doubtful_positions", "settle_unknown", "refresh_register", "read_market"]
OTHERS = ["check_integrity", "write_snapshot", "beat", "reload", "find_missing_numbers"]


@pytest.mark.parametrize("step", [*LATER, *OTHERS])
def test_a_known_failure_elsewhere_closes_the_entries_and_holds_no_exit(bench: Bench, step: str) -> None:
    bench.steps.due, bench.steps.does = [close(1)], {step: lambda: False}
    view = bench.run()
    assert (bench.exits(), view.exits_examined) == ([1], step != "decide_exits")
    assert bench.steps.watched == [step != "decide_exits"]
    bench.steps.intents = 1
    bench.wait(INTEGRITY)
    view = bench.run()
    if step not in ("write_snapshot", "beat"):  # après les intentions : ``entry_doubts`` les dira au passage suivant
        assert view.state in (XmState.EXITS_ONLY, XmState.RESUMING)
        assert bench.steps.intents == 1
    assert bench.exits() == [1]


@pytest.mark.parametrize("step", [*LATER, *OTHERS, "after_whole_pass"])
def test_an_unexpected_failure_locks_the_entries_and_holds_no_exit(bench: Bench, step: str) -> None:
    bench.steps.due, bench.steps.does = [close(1)], {step: raising(TypeError("défaut"))}
    view = bench.run()
    assert (view.state, view.exits_examined) == (XmState.ENTRIES_LOCKED, step != "decide_exits")
    assert bench.steps.watched == [step != "decide_exits"]
    assert bench.exits() == [1]
    bench.steps.does, bench.steps.intents = {}, 1
    view = bench.run()  # tout va bien de nouveau : seul un redémarrage rouvre
    assert (view.state, bench.exits(), bench.steps.intents) == (XmState.ENTRIES_LOCKED, [1], 1)


def test_an_absent_price_holds_no_exit(running: Bench) -> None:
    running.steps.due, running.steps.doubts = [close(1)], ("aucun prix à jour",)
    view = running.run()
    assert (running.exits(), view.state) == ([1], XmState.EXITS_ONLY)


def test_an_exit_blocked_by_our_own_failure_was_not_examined(running: Bench) -> None:
    """Sa réponse n'a pas pu être relue, ou le journal a refusé son départ : le gardien doit pouvoir la fermer."""
    running.steps.due, running.steps.acts = [close(1), close(2)], {1: ExitAct.BLOCKED}
    with capture_logs() as logs:
        view = running.run()
    assert (view.state, view.exits_examined) == (XmState.EXITS_ONLY, False)
    assert "after_whole_pass" not in running.calls
    [told] = [log for log in logs if log["event"] == "xm_loop.exits_held"]
    assert (told["position_tickets"], told["why"]) == ([1], ["OWN_FAILURE"])
    running.steps.acts.clear()
    assert running.run().exits_examined


def test_a_failed_reconciliation_that_holds_no_exit_changes_nothing_for_the_guardian(running: Bench) -> None:
    """Le numéro d'une entrée que la base refuse ne doit pas faire fermer tout le compte."""
    running.steps.due = [close(1)]
    running.steps.does["settle_unknown"] = lambda: False
    view = running.run()
    assert (view.state, view.exits_examined) == (XmState.EXITS_ONLY, True)


def test_an_exit_that_closes_the_gateway_leaves_the_blocked_one_not_examined(running: Bench) -> None:
    steps = running.steps
    steps.due, steps.acts = [close(1), close(2)], {1: ExitAct.BLOCKED}
    steps.does["exit:2"] = doing(lambda: setattr(steps, "gateway", False))
    view = running.run()
    assert (running.exits(), view.exits_examined) == ([1, 2], False)
    assert "settle_unknown" not in running.calls


def test_one_broken_exit_does_not_hold_the_others(running: Bench) -> None:
    """Le gardien doit pouvoir prendre le relais : les sorties ne sont pas dites examinées."""
    running.steps.due = [close(1), close(2), cancel(3)]
    running.steps.acts = {1: TypeError("défaut")}
    view = running.run()
    assert running.exits() == [1, 2, 3]
    assert (view.state, view.exits_examined) == (XmState.ENTRIES_LOCKED, False)


@pytest.mark.parametrize("act", [lambda: False, raising(TypeError("défaut"))], ids=["echec-connu", "defaut"])
def test_a_failed_decision_says_the_exits_were_not_examined(running: Bench, act: Callable[[], object]) -> None:
    """Une fermeture peut manquer au carnet : le gardien ne doit pas croire tout en ordre."""
    running.steps.does["decide_exits"] = act
    assert not running.run().exits_examined


def test_an_unreadable_mandate_is_a_doubt_and_not_a_failure(running: Bench) -> None:
    """Sinon, le gardien fermerait tout."""
    running.steps.doubts = ("mandat illisible",)
    view = running.run()
    assert (view.state, view.exits_examined) == (XmState.EXITS_ONLY, True)


def test_an_unreadable_book_is_never_nothing_due(running: Bench) -> None:
    running.steps.book_read = False
    view = running.run()
    assert (view.state, view.exits_examined) == (XmState.EXITS_ONLY, False)


def test_positions_unread_hold_a_close_but_not_a_cancellation(running: Bench) -> None:
    running.steps.due = [close(1), cancel(2)]
    running.steps.does["read_positions"] = lambda: False
    with capture_logs() as logs:
        view = running.run()
    assert (running.exits(), view.exits_examined) == ([2], False)
    [told] = [log for log in logs if log["event"] == "xm_loop.exits_held"]
    assert (told["position_tickets"], told["order_tickets"], told["why"]) == ([1], [], ["POSITIONS_UNREAD"])
    assert told["longest_wait_seconds"] == PASS


# --- la passerelle ----------------------------------------------------------------------------------------------------


def test_a_closed_gateway_is_rebuilt_at_every_pass(running: Bench) -> None:
    """Une sortie peut l'attendre."""
    running.steps.gateway, running.steps.due = False, [close(1)]
    running.steps.does["rebuild"] = lambda: False
    for _ in range(3):
        view = running.run()
        assert (running.calls.count("rebuild"), running.exits(), view.exits_examined) == (1, [], False)
    running.steps.does.clear()
    assert running.run().exits_examined
    assert running.exits() == [1]


def test_a_gateway_that_closes_during_the_exits_holds_the_rest(running: Bench) -> None:
    steps = running.steps
    steps.due = [close(1), close(2)]

    def shut() -> bool:
        steps.gateway = False
        return True

    steps.does["exit:1"] = shut
    view = running.run()
    assert (running.exits(), view.exits_examined) == ([1], False)
    assert "settle_unknown" not in running.calls
    steps.does.clear()
    steps.acts = {1: ExitAct.WAITS}  # sa fermeture est peut-être partie : elle attend, et ne retient pas l'autre
    assert running.run().exits_examined
    assert 2 in running.exits()


def test_the_journal_is_swept_from_time_to_time(running: Bench) -> None:
    running.run()
    assert "sweep" not in running.calls
    running.wait(SWEEP)
    running.run()
    assert running.calls[1] == "sweep"
    running.wait(SWEEP)
    running.steps.does["sweep"] = lambda: False
    running.run()
    assert running.calls[1:3] == ["sweep", "rebuild"]


def test_a_gateway_closed_to_entries_takes_no_intent_even_without_a_named_doubt(running: Bench) -> None:
    running.steps.aside, running.steps.intents = True, 1
    assert running.run().state is XmState.EXITS_ONLY
    assert running.steps.intents == 1


def test_a_defect_while_asking_for_the_entries_never_wakes_the_guardian(running: Bench) -> None:
    """Cette lecture ne sert qu'aux entrées : les sorties ont bien été examinées."""
    running.steps.due = [close(1)]
    running.steps.does["entries_open"] = raising(TypeError("défaut"))
    view = running.run()
    assert (view.state, view.exits_examined, running.exits()) == (XmState.ENTRIES_LOCKED, True, [1])


def test_a_command_set_aside_is_tried_again_after_the_exits_and_without_haste(running: Bench) -> None:
    running.steps.aside, running.steps.due = True, [close(1)]
    running.run()
    assert "rebuild" not in running.calls
    running.wait(ASIDE)
    running.run()
    assert before(running.calls, "exit:1", ["rebuild"])


def test_a_clock_set_back_suspends_neither_the_sweep_nor_the_integrity(running: Bench) -> None:
    running.clock.advance(-3600)
    running.seconds += INTEGRITY
    running.run()
    assert {"sweep", "check_integrity"} <= set(running.calls)


# --- la reprise -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("missing", PROOFS)
def test_without_its_two_proofs_nothing_leaves(bench: Bench, missing: str) -> None:
    bench.steps.due, bench.steps.does = [close(1)], {missing: lambda: False}
    view = bench.run()
    assert bench.calls == [*PROOFS[: PROOFS.index(missing) + 1], "beat"]
    assert (view.state, view.exits_examined) == (XmState.STARTING, False)
    bench.steps.does.clear()
    assert bench.run().state is XmState.OPEN
    assert bench.exits() == [1]


def test_a_lease_not_proven_in_an_ordinary_pass_closes_the_entries_only(running: Bench) -> None:
    """Le départ d'une sortie prouve lui-même le bail ; seul un bail pris par un autre arrête les sorties."""
    running.steps.due, running.steps.intents = [close(1)], 1
    running.steps.does["prove_lease"] = lambda: False
    view = running.run()
    assert (view.state, view.exits_examined) == (XmState.EXITS_ONLY, True)
    assert (running.exits(), running.steps.intents, "prove_account" in running.calls) == ([1], 1, False)


@pytest.mark.parametrize(
    ("late", "outage_over"),
    [
        ("reload", False),
        ("decide_exits", False),
        ("find_missing_numbers", True),
        ("settle_unknown", True),
        ("refresh_register", True),
    ],
)
def test_the_recovery_lasts_until_each_of_its_steps_succeeded(bench: Bench, late: str, outage_over: bool) -> None:
    """La durée de la coupure, elle, repart de zéro dès que la base est relue et les sorties examinées."""
    bench.steps.due, bench.steps.does = [close(1)], {late: lambda: False}
    for _ in range(2):
        assert bench.run().state is XmState.RESUMING
        assert "prove_account" in bench.calls  # tant qu'elle dure, les deux preuves sont refaites
        assert (bench.exits(), "after_whole_pass" in bench.calls) == ([1], outage_over)
    assert True not in bench.steps.whole  # la reprise n'est pas finie : rien ne prouve un compte vide
    bench.steps.does.clear()
    assert bench.run().state is XmState.OPEN
    assert late in bench.calls
    assert "rebuild" not in bench.calls  # ce qui a réussi ne se refait pas


EVERY_STEP = ["prove_lease", "read_positions", "exit:1", *LATER, "check_integrity", "take_intent", "write_snapshot"]


def ready(bench: Bench) -> Bench:
    """Un passage qui appelle toutes les étapes, une sortie due et deux intentions en file."""
    bench.run()
    bench.wait(INTEGRITY)
    bench.steps.due, bench.steps.intents = [close(1)], 2
    return bench


@pytest.mark.parametrize("step", [*EVERY_STEP, "beat", "after_whole_pass"])
def test_a_lost_base_ends_the_pass_at_once(bench: Bench, step: str) -> None:
    """Rien ne part sans être écrit : aucune autre étape, aucune autre sortie."""
    ready(bench).steps.does[step] = raising(BaseLostError("base perdue"))
    view = bench.run()
    assert bench.calls[-2:] == [step, "while_base_lost"]
    assert (view.state, view.exits_examined) == (XmState.BASE_LOST, False)


@pytest.mark.parametrize("step", EVERY_STEP)
def test_a_lost_terminal_ends_the_pass_but_the_base_hears_the_beat(bench: Bench, step: str) -> None:
    ready(bench).steps.does[step] = raising(TerminalLostError("terminal perdu"))
    view = bench.run()
    assert bench.calls[-2:] == [step, "beat"]
    assert (view.state, view.exits_examined) == (XmState.RESUMING, False)


@pytest.mark.parametrize("error", [BaseLostError("base perdue"), TerminalLostError("terminal perdu")])
def test_the_return_starts_with_a_whole_recovery(running: Bench, error: Exception) -> None:
    running.steps.does["prove_lease"] = raising(error)
    running.run()
    running.steps.does.clear()
    running.steps.due, running.steps.intents = [close(1)], 1
    assert running.run().state is XmState.OPEN
    assert running.calls[: len(BEFORE_EXITS) + 1] == [*BEFORE_EXITS, "exit:1"]
    assert running.steps.intents == 1


def test_a_brief_return_of_the_base_is_not_a_whole_pass(running: Bench) -> None:
    """La durée de la coupure n'est remise à zéro que par un passage entier."""
    lost = raising(BaseLostError("base perdue"))
    for step in ("prove_lease", "read_positions", "refresh_register"):
        running.steps.does = {step: lost}
        assert running.run().state is XmState.BASE_LOST
        assert "after_whole_pass" not in running.calls
    running.steps.does = {}
    running.run()
    assert running.calls[-1] == "after_whole_pass"


@pytest.mark.parametrize(("step", "succeeded"), [("read_market", False), ("write_snapshot", True)])
def test_a_failure_foreign_to_the_base_does_not_keep_the_outage_counting(
    running: Bench, step: str, succeeded: bool
) -> None:
    """Sinon, deux coupures brèves à des heures d'écart finiraient par tout fermer. Croire le compte vide demande encore
    que tout réussisse, sauf la photographie : elle ne dit rien du compte."""
    running.steps.does[step] = lambda: False
    running.run()
    assert running.calls[-1] == "after_whole_pass"
    running.steps.does.clear()
    running.run()
    assert running.steps.whole == [True, succeeded, True]


def test_two_brief_outages_are_not_one_long_one_when_the_register_fails(running: Bench) -> None:
    """Le registre échoue entre les deux : chacune des deux coupures compte seule."""
    running.steps.whole.clear()
    for _ in range(2):
        running.steps.does = {"prove_lease": raising(BaseLostError("base perdue"))}
        running.run()
        running.steps.does = {"refresh_register": lambda: False}
        assert running.run().state is XmState.RESUMING
    assert (running.steps.outages, running.steps.whole) == ([True, True], [False, False])


def test_a_journal_not_read_again_keeps_the_outage_counting(running: Bench) -> None:
    """Aucune sortie n'est due, donc rien n'est retenu : la passerelle fermée suffit pourtant à dire que la base n'est
    pas relue."""
    running.steps.does = {"prove_lease": raising(BaseLostError("base perdue"))}
    running.run()
    running.steps.whole.clear()
    running.steps.does = {"rebuild": lambda: False}
    assert running.run().state is XmState.RESUMING
    assert running.steps.whole == []


def test_base_and_terminal_lost_together_say_the_base(running: Bench) -> None:
    running.steps.does = {
        "read_positions": raising(TerminalLostError("terminal perdu")),
        "beat": raising(BaseLostError("base perdue")),
    }
    assert running.run().state is XmState.BASE_LOST
    assert running.calls[-1] == "while_base_lost"
    assert running.steps.outages == [True]


def test_the_terminal_lost_during_the_outage_rule_is_told_once(running: Bench) -> None:
    running.steps.does = {
        "prove_lease": raising(BaseLostError("base perdue")),
        "while_base_lost": raising(TerminalLostError("terminal perdu")),
    }
    with capture_logs() as logs:
        for _ in range(3):
            assert running.run().state is XmState.BASE_LOST
    told = [log["event"] for log in logs if log["log_level"] in ("error", "critical")]
    assert told == ["xm_loop.base_lost", "xm_loop.terminal_lost"]


def test_a_failure_while_the_base_is_lost_goes_on_counting(running: Bench) -> None:
    running.steps.does = {
        "prove_lease": raising(BaseLostError("base perdue")),
        "while_base_lost": raising(TypeError("défaut")),
    }
    for _ in range(2):
        assert running.run().state is XmState.BASE_LOST
        assert running.calls == ["prove_lease", "while_base_lost"]


def test_the_outage_rule_may_stop_everything_too(running: Bench) -> None:
    running.steps.does = {
        "prove_lease": raising(BaseLostError("base perdue")),
        "while_base_lost": raising(ServiceHaltError(Halt.OTHER_ACCOUNT)),
    }
    assert running.run().ended == Ended(kind=EndKind.HALTED, halt=Halt.OTHER_ACCOUNT)


def test_the_base_lost_again_in_its_own_step_is_not_a_defect(running: Bench) -> None:
    running.steps.does = {step: raising(BaseLostError("base perdue")) for step in ("prove_lease", "while_base_lost")}
    running.run()
    running.steps.does = {}
    assert running.run().state is XmState.OPEN


def test_a_long_outage_is_told_once(running: Bench) -> None:
    running.steps.does["prove_lease"] = raising(BaseLostError("adresse-de-la-base"))
    with capture_logs() as logs:
        for _ in range(5):
            running.run()
        running.steps.does.clear()
        running.run()
        running.steps.does["prove_lease"] = raising(BaseLostError("adresse-de-la-base"))
        running.run()
    assert [log["event"] for log in logs if log["log_level"] == "error"] == ["xm_loop.base_lost"] * 2
    assert "adresse-de-la-base" not in str(logs)


# --- ce qui arrête tout -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("halt", list(Halt))
@pytest.mark.parametrize("step", EVERY_STEP)
def test_three_cases_stop_everything_exits_included(bench: Bench, halt: Halt, step: str) -> None:
    ready(bench).steps.does[step] = raising(ServiceHaltError(halt))
    with capture_logs() as logs:
        view = bench.run()
    assert bench.calls[-1] == step
    assert view.ended == Ended(kind=EndKind.HALTED, halt=halt)
    assert [log["reason"] for log in logs if log["log_level"] == "critical"] == [halt.value]
    with pytest.raises(LoopEndedError):
        bench.loop.run_once()


def test_a_lost_base_is_not_a_lost_lease(running: Bench) -> None:
    running.steps.does["prove_lease"] = raising(BaseLostError("base perdue"))
    assert running.run().ended is None


def test_a_crash_is_never_held(running: Bench) -> None:
    running.steps.does["settle_unknown"] = raising(KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        running.run()
    assert "beat" not in running.calls


def test_a_second_pass_never_starts_inside_the_first(running: Bench) -> None:
    refused: list[bool] = []

    def again() -> bool:
        with pytest.raises(LoopBusyError):
            running.loop.run_once()
        refused.append(True)
        return True

    running.steps.does["read_market"] = again
    assert (running.run().state, refused) == (XmState.OPEN, [True])


# --- l'arrêt demandé --------------------------------------------------------------------------------------------------


def left(
    *positions: tuple[int, ...], flat: bool = False, resting: tuple[int, ...] = (), unsettled: tuple[UUID, ...] = ()
) -> Left:
    return Left(
        positions=tuple(frozenset(numbers) for numbers in positions),
        proven_flat=flat,
        resting_orders=resting,
        unsettled_entries=unsettled,
    )


def test_a_stop_closes_the_entries_first_and_cancels_what_rests(running: Bench) -> None:
    running.steps.intents, running.steps.remains = 1, left((1,))
    running.loop.request_stop()
    view = running.run()
    assert (view.state, view.ended, view.left) == (XmState.STOP_REQUESTED, None, left((1,)))
    assert running.steps.intents == 1
    assert before(running.calls, "decide_exits", ["cancel_resting_orders"])
    assert before(running.calls, "cancel_resting_orders", ["refresh_register"])


def test_a_stop_asked_during_a_pass_takes_no_other_intent(running: Bench) -> None:
    running.steps.intents = 2
    running.steps.does["take_intent"] = doing(running.loop.request_stop)
    running.run()
    assert running.steps.intents == 1


def test_a_stop_asked_during_a_pass_never_ends_on_that_pass(running: Bench) -> None:
    """Ses positions ont été lues avant l'intention qui vient de partir : « à plat » serait faux."""
    running.steps.intents, running.steps.remains = 1, FLAT
    running.steps.does["take_intent"] = doing(running.loop.request_stop)
    view = running.run()
    assert (view.state, view.ended, view.left) == (XmState.STOP_REQUESTED, None, None)
    assert "left" not in running.calls
    assert running.run().ended == Ended(kind=EndKind.FLAT)


@pytest.mark.parametrize(
    ("remains", "ended"),
    [
        (FLAT, EndKind.FLAT),
        (left(), None),  # une seule lecture vide ne prouve rien
        (left(flat=True, resting=(7,)), None),
        (left(flat=True, unsettled=(ENTRY,)), None),
        (left((1,)), None),
        (None, None),
    ],
    ids=["a-plat", "vide-une-fois", "ordre-en-attente", "entree-sans-issue", "position", "illisible"],
)
def test_a_stop_ends_only_on_a_proof(running: Bench, remains: Left | None, ended: EndKind | None) -> None:
    running.steps.remains = remains
    if remains is None:
        running.steps.does["left"] = lambda: False
    running.loop.request_stop()
    view = running.run()
    assert (None if view.ended is None else view.ended.kind) is ended


@pytest.mark.parametrize(
    ("named", "ended"),
    [({1, 2}, True), ({11, 2}, True), ({1, 2, 99}, True), ({1}, False), ({99}, False), (set(), False)],
)
def test_a_stop_leaves_only_the_positions_named_one_by_one(running: Bench, named: set[int], ended: bool) -> None:
    """Une position se nomme par l'un ou l'autre de ses deux numéros."""
    running.steps.remains = left((1, 11), (2,))
    running.loop.request_stop()
    running.loop.allow_left_open(frozenset(named))
    view = running.run()
    assert (view.ended == Ended(kind=EndKind.POSITIONS_LEFT)) is ended


@pytest.mark.parametrize("remains", [left((1,), resting=(7,)), left((1,), unsettled=(ENTRY,))])
def test_naming_a_position_never_hides_an_order_that_may_open_another(running: Bench, remains: Left) -> None:
    running.steps.remains = remains
    running.loop.request_stop()
    running.loop.allow_left_open(frozenset({1}))
    view = running.run()
    assert (view.ended, view.left) == (None, remains)  # l'écran nomme ce qui retient


def test_a_confirmed_stop_does_not_wait_for_a_closed_market(running: Bench) -> None:
    """La fermeture attend l'ouverture ; le propriétaire a nommé la position : l'arrêt a lieu."""
    running.steps.due, running.steps.acts = [close(1)], {1: ExitAct.WAITS}
    running.steps.remains = left((1,))
    running.loop.request_stop()
    running.loop.allow_left_open(frozenset({1}))
    assert running.run().ended == Ended(kind=EndKind.POSITIONS_LEFT)


@pytest.mark.parametrize("error", [BaseLostError("base perdue"), TerminalLostError("terminal perdu")])
def test_a_stop_never_ends_on_an_interrupted_pass(running: Bench, error: Exception) -> None:
    running.loop.request_stop()
    running.steps.does["settle_unknown"] = raising(error)
    view = running.run()
    assert (view.ended, view.left) == (None, None)


@pytest.mark.parametrize("step", ["beat", "left", "after_whole_pass"])
def test_a_terminal_lost_after_the_steps_finishes_the_pass_without_an_end(running: Bench, step: str) -> None:
    """Le terminal se perd après les étapes, pendant un arrêt demandé, alors que tout est à plat. Le passage finit et
    se montre, les sorties restent surveillées, et la fin ne se prononce qu'après une reprise entière."""
    running.loop.request_stop()
    running.steps.does[step] = raising(TerminalLostError("terminal perdu"))
    watched = len(running.steps.watched)
    begun = running.seconds
    view = running.run()
    assert (view.finished_at, view.ended, view.left) == (begun, None, None)
    assert running.loop.view is view and len(running.steps.watched) == watched + 1
    assert running.steps.outages == []  # la base répond : sa règle ne compte pas
    del running.steps.does[step]
    assert running.run().ended == Ended(kind=EndKind.FLAT)
    assert "rebuild" in running.calls and "reload" in running.calls


def test_a_snapshot_never_written_does_not_hold_a_stop(running: Bench) -> None:
    running.steps.does["write_snapshot"] = lambda: False
    running.run()
    running.loop.request_stop()
    assert running.run().ended == Ended(kind=EndKind.FLAT)


def test_positions_unread_never_end_a_stop(running: Bench) -> None:
    running.loop.request_stop()
    running.steps.does["read_positions"] = lambda: False
    assert running.run().ended is None


# --- ce qu'un autre fil voit ------------------------------------------------------------------------------------------


def test_the_view_gives_the_state_and_the_hour_in_one_reading(bench: Bench) -> None:
    assert bench.loop.view == LoopView(state=XmState.STARTING)
    seen: list[LoopView] = []
    bench.steps.does["read_positions"] = doing(lambda: seen.append(bench.loop.view))
    begun = bench.seconds
    done = bench.run()
    [during] = seen
    # Bail et compte prouvés : l'état change sans attendre la fin d'un premier passage qui peut être long.
    assert (during.state, during.finished_at, during.exits_once_examined) == (XmState.RESUMING, None, False)
    assert (done.state, done.finished_at, done.exits_once_examined) == (XmState.OPEN, begun, True)
    assert bench.loop.view is done


def test_a_frozen_pass_leaves_the_hour_of_the_last_one(running: Bench) -> None:
    last = running.loop.view
    seen: list[LoopView] = []

    def frozen() -> bool:
        running.wait(600)
        seen.append(running.loop.view)
        return True

    running.steps.does["settle_unknown"] = frozen
    running.run()
    assert seen == [last]


@pytest.mark.parametrize("step", ["prove_lease", "prove_account", "read_positions"])
@pytest.mark.parametrize("error", [BaseLostError("base perdue"), TerminalLostError("terminal perdu")])
def test_the_waiting_exits_are_watched_whatever_is_cut(bench: Bench, step: str, error: Exception) -> None:
    """Le silence de cette ligne dit qu'une boucle est figée : une base coupée ne doit pas l'interrompre."""
    bench.steps.does = {step: raising(error), "while_base_lost": raising(TerminalLostError("terminal perdu"))}
    bench.run()
    bench.steps.does.clear()
    bench.run()
    assert bench.steps.watched == [False, True]


def test_a_failed_watch_locks_the_entries_and_holds_no_exit(running: Bench) -> None:
    running.steps.due = [close(1)]
    running.steps.does["watch_exits"] = raising(BaseLostError("base perdue"))
    view = running.run()
    assert (view.state, view.exits_examined, running.exits()) == (XmState.ENTRIES_LOCKED, True, [1])


def test_an_interrupted_pass_is_a_finished_pass(running: Bench) -> None:
    """La boucle vit : le signe de vie dit l'état, il ne disparaît pas."""
    running.steps.does["prove_lease"] = raising(BaseLostError("base perdue"))
    begun = running.seconds
    view = running.run()
    assert (view.finished_at, view.exits_once_examined) == (begun, True)


def test_a_base_lost_before_the_account_is_verified_stays_a_start(bench: Bench) -> None:
    """Aucun signe de vie ne s'écrit pour un compte jamais vérifié."""
    bench.steps.does["prove_lease"] = raising(BaseLostError("base perdue"))
    assert bench.run().state is XmState.STARTING
    assert bench.steps.outages == [False]  # l'étape alerte, mais la durée ne court pas


def test_the_beat_names_the_state(running: Bench) -> None:
    running.steps.doubts = ("gardien absent",)
    running.run()
    assert running.steps.beats == [XmState.OPEN, XmState.EXITS_ONLY]


def test_a_defect_is_critical_once_then_a_warning(running: Bench) -> None:
    running.steps.does["read_market"] = raising(TypeError("texte-du-serveur"))
    with capture_logs() as logs:
        running.run()
        running.run()
    told = [log["log_level"] for log in logs if log["event"] == "xm_loop.entries_locked"]
    assert told == ["critical", "warning"]
    assert "texte-du-serveur" not in str(logs)


def test_locked_entries_are_told_again_every_five_minutes_even_without_a_new_defect(running: Bench) -> None:
    """Seul un redémarrage les rouvre : le propriétaire doit pouvoir l'apprendre longtemps après la panne."""
    running.steps.does["read_market"] = raising(TypeError("texte-du-serveur"))
    with capture_logs() as logs:
        running.run()
        del running.steps.does["read_market"]
        for _ in range(int(700 / PASS)):
            running.run()
    told = [(log["log_level"], log["step"], log["error"]) for log in logs if log["event"] == "xm_loop.entries_locked"]
    assert told == [("critical", "MARKET", "TypeError")] * 3
    assert running.loop.view.state is XmState.ENTRIES_LOCKED


# --- les réglages -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "zero"),
    [
        ("sweep_period", timedelta(0)),
        ("set_aside_retry", timedelta(0)),
        ("integrity_period", timedelta(0)),
        ("max_intents_per_pass", 0),
    ],
)
def test_no_setting_is_zero(name: str, zero: object) -> None:
    with pytest.raises(ValueError, match=r"boucle|intention"):
        settings(**{name: zero})
