"""Une issue jamais prouvée retient les entrées : la ligne critique, sa répétition et sa fin. La règle seule, puis la
vraie boucle d'un compte XM, puis la vraie relecture des issues. Le courtier et la base sont fictifs."""

from __future__ import annotations

from collections.abc import Callable, MutableMapping, Sequence
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.dispatch_support import Command, cancelling, closing, entry, moving_stop, partial_closing
from tests.unit.test_mt5_xm_settling import Bench, Broker, broker
from tests.unit.test_runtime_xm_exits import A
from tests.unit.test_runtime_xm_steps import Case, Running
from traderia.control_service.repeated_alerts import REPEAT
from traderia.control_service.unproven_outcomes import WAIT, UnprovenOutcomes
from traderia.control_service.xm_loop import BaseLostError, XmState
from traderia.core.contracts.enums import CommandStatus
from traderia.mt5.reconcile import ReconcileStatus
from traderia.mt5.xm_settling import OutcomesRead
from traderia.storage.db.command_journal import CommandJournalError

__all__ = ["broker"]

pytestmark = pytest.mark.unit

HELD, OVER = "unproven_outcomes.entries_held", "unproven_outcomes.over"
PASS = 2
MINUTE, AGAIN = int(WAIT.total_seconds()) // PASS, int(REPEAT.total_seconds()) // PASS  # en passages
UNPROVEN, PROVEN = OutcomesRead(settled=False, unproven=("CLOSE",)), OutcomesRead(settled=True)

type Lines = Sequence[MutableMapping[str, Any]]


def said(lines: Lines, event: str) -> int:
    return sum(line["event"] == event for line in lines)


# --- la règle, seule --------------------------------------------------------------------------------------------------


class Alert:
    def __init__(self) -> None:
        self.now = 1_000.0
        self.unproven = UnprovenOutcomes(account_ref=A, monotonic=lambda: self.now)

    def after(self, seconds: float, *kinds: str) -> Lines:
        self.now += seconds
        with capture_logs() as lines:
            self.unproven.read(kinds)
            self.unproven.tell()
        return lines


def test_it_is_said_after_a_minute_then_every_five() -> None:
    alert = Alert()
    assert alert.after(0, "CLOSE") == [] and alert.after(59, "CLOSE") == []
    (line,) = alert.after(1, "CLOSE", "ENTRY", "CLOSE")
    assert line == {  # ni numéro de position, ni numéro d'ordre
        "event": HELD,
        "log_level": "critical",
        "account_ref": A,
        "held_seconds": 60,
        "commands": 3,
        "kinds": {"CLOSE": 2, "ENTRY": 1},
        "effect": "plus aucune entrée sur ce compte ; une fermeture sans réponse retient la suivante sur sa position",
    }
    assert alert.after(299, "ENTRY") == []
    (again,) = alert.after(1, "ENTRY")
    assert again["event"] == HELD and again["kinds"] == {"ENTRY": 1}


def test_an_answer_only_late_says_nothing_at_all() -> None:
    alert = Alert()
    assert alert.after(0, "CLOSE") == [] and alert.after(59, "CLOSE") == []
    assert alert.after(0) == []


def test_its_end_is_said_once_and_the_next_one_starts_from_zero() -> None:
    alert = Alert()
    alert.after(0, "CLOSE")
    alert.after(90, "CLOSE")
    (line,) = alert.after(10)
    assert line == {"event": OVER, "log_level": "info", "account_ref": A, "held_seconds": 100}
    assert alert.after(10) == []
    assert alert.after(10, "CLOSE") == [] and alert.after(59, "CLOSE") == []
    assert said(alert.after(1, "CLOSE"), HELD) == 1


# --- dans la vraie boucle ---------------------------------------------------------------------------------------------


@pytest.fixture
def running() -> Running:
    """Les entrées sont ouvertes, puis une issue reste inconnue. Aucune position n'est due : rien d'autre n'alerte."""
    started = Running(Case())
    assert started.passes(3) is XmState.OPEN
    started.case.outcomes_read = UNPROVEN
    return started


def test_the_loop_says_it_while_no_exit_is_due_and_says_the_end(running: Running) -> None:
    with capture_logs() as lines:
        running.passes(MINUTE)
        assert said(lines, HELD) == 0
        running.passes(1)
        assert said(lines, HELD) == 1 and not running.case.bench.due()
        running.passes(AGAIN)
        assert said(lines, HELD) == 2 and said(lines, OVER) == 0
        running.case.outcomes_read = PROVEN
        assert running.passes(2) is XmState.OPEN
    assert said(lines, OVER) == 1


def test_a_reading_that_fails_neither_ends_it_nor_hides_it(running: Running) -> None:
    running.passes(MINUTE + 1)
    running.case.fails["outcomes"] = CommandJournalError("lente")
    with capture_logs() as lines:
        running.passes(AGAIN)
    assert said(lines, HELD) == 1 and said(lines, OVER) == 0


def test_it_is_still_said_while_the_base_is_lost(running: Running) -> None:
    running.passes(MINUTE + 1)
    running.case.fails["lease_beat"] = BaseLostError("liaison")
    with capture_logs() as lines:
        assert running.passes(AGAIN) is XmState.BASE_LOST
    assert said(lines, HELD) == 1 and said(lines, OVER) == 0


# --- ce que la vraie relecture en dit ---------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("make", "kind"),
    [
        (entry, "ENTRY"),
        (closing, "CLOSE"),
        (partial_closing, "PARTIAL_CLOSE"),
        (moving_stop, "MOVE_STOP"),
        (cancelling, "CANCEL_PENDING"),
    ],
)
def test_every_kind_without_an_outcome_is_named(broker: Broker, make: Callable[[], Command], kind: str) -> None:
    read = Bench(make()).outcomes.run()
    assert not read.settled and read.unproven == (kind,)


def test_what_was_not_read_counts_too(broker: Broker) -> None:
    """Un envoi interrompu, une suite abîmée, une commande illisible : le journal les donne, sans leur sorte."""
    bench = Bench(entry(), closing())
    sending, unreadable = bench.states
    bench.states[sending] = CommandStatus.SENDING
    bench.unreadable = {unreadable}
    assert bench.outcomes.run().unproven == ("NOT_READ", "NOT_READ")


@pytest.mark.parametrize("make", [entry, closing])
def test_what_the_register_still_holds_counts_too(broker: Broker, make: Callable[[], Command]) -> None:
    """Le journal dit la commande réglée, le courtier ne le confirme pas : le registre retient encore les entrées."""
    bench = Bench(make())
    (command_id,) = bench.states
    assert not bench.outcomes.run().settled
    bench.states[command_id] = CommandStatus.FILLED
    for _ in range(3):
        read = bench.outcomes.run()
        assert bench.book.blocking and not read.settled and read.unproven == ("NOT_READ",)
        bench.now += 3_600
    broker.answer = ReconcileStatus.FILLED
    read = bench.outcomes.run()
    assert not bench.book.blocking and read.settled and read.unproven == ()


def test_it_is_empty_exactly_when_everything_is_proven(broker: Broker) -> None:
    bench = Bench(entry(), closing(), closing())
    assert len(bench.outcomes.run().unproven) == 3
    broker.answer = ReconcileStatus.FILLED
    bench.now += 3_600  # une entrée se relit de moins en moins souvent
    read = bench.outcomes.run()
    assert read.settled and read.unproven == ()


def test_a_restart_names_the_same_commands(broker: Broker) -> None:
    """Elles viennent du journal, pas de la mémoire du programme."""
    first = Bench(closing())
    before = first.outcomes.run().unproven
    again = Bench(*first.commands.values())
    assert again.outcomes.run().unproven == before == ("CLOSE",)
