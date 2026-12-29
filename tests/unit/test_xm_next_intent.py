"""L'intention en tête de la file d'un compte XM : regardée, puis choisie ou laissée (ADR 0058, § 8)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW, intent
from tests.unit.test_runtime_entry_sending import Queue
from tests.unit.test_runtime_xm_failures import CUT, caused
from tests.xm_entry_support import LookedQueue
from traderia.control_service.loop import Intake
from traderia.control_service.xm_entry_wait import EntryWait, Prepared
from traderia.control_service.xm_loop import BaseLostError
from traderia.core.contracts import TradeIntent
from traderia.core.ports import FixedClock
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_interruptions import Interruptions
from traderia.runtime.xm_next_intent import ChosenQueue, NextIntent
from traderia.storage.db.entry_outcomes import EntryOutcomeError
from traderia.storage.db.queues import QueueError

pytestmark = pytest.mark.unit

A = "xm-demo-a"
READY, READING = Prepared.READY, Prepared.READING


class Bench:
    def __init__(self, *intents: TradeIntent) -> None:
        self.memory = Queue()
        self.memory.ready = [Queue.message(one, message_id=place) for place, one in enumerate(intents, start=1)]
        self.watch = Interruptions(XmFailures(account_ref=A, lease_taken=lambda: False))
        self.looked = LookedQueue(self.memory)
        self.queue = ChosenQueue(self.looked, self.watch)
        self.clock = FixedClock(NOW)
        self.answers: list[Prepared] = []
        self.prepared: list[str] = []
        self.nothing_to_read = False
        self.unread: Exception | None = None
        self.cut_while_reading = False
        self.chosen: list[int] = []
        self.next = NextIntent(
            account_ref=A,
            first=self.queue.first,
            choose=self.choose,
            nothing_to_read=self.asked,
            prepare=self.prepare,
            cut=self.watch.cut,
            wait=EntryWait(
                account_ref=A,
                longest=timedelta(seconds=40),
                left=timedelta(seconds=10),
                clock=self.clock,
                monotonic=lambda: self.clock.now().timestamp(),
            ),
        )

    def choose(self, message_id: int) -> None:
        self.chosen.append(message_id)
        self.queue.choose(message_id)

    def asked(self, _wanted: TradeIntent) -> bool:
        if self.unread is not None:
            self.watch.note(self.unread)
            raise self.unread
        return self.nothing_to_read

    def prepare(self, symbol: str) -> Prepared:
        self.prepared.append(symbol)
        if self.cut_while_reading:
            self.watch.note(BaseLostError("base"))
        return self.answers.pop(0) if self.answers else READY

    def look(self) -> Intake | None:
        self.watch.begin()
        return self.next.look()


def waiting(*answers: Prepared) -> Bench:
    bench = Bench(intent(), intent())
    bench.answers = list(answers)
    return bench


def test_an_empty_queue_reads_nothing() -> None:
    bench = Bench()
    assert bench.look() is Intake.EMPTY and bench.prepared == [] and bench.chosen == []


def test_the_first_intent_is_chosen_once_its_facts_are_ready() -> None:
    bench = waiting(READING, Prepared.QUOTA_BUSY, READY)
    assert [bench.look(), bench.look()] == [Intake.EMPTY, Intake.EMPTY] and bench.chosen == []
    assert bench.look() is None and bench.chosen == [1]
    assert [one.message_id for one in bench.queue.claim("control")] == [1]
    assert [one.message_id for one in bench.memory.ready] == [2]


def test_too_many_symbols_do_not_make_it_wait() -> None:
    bench = waiting(Prepared.TOO_MANY_SYMBOLS)
    assert bench.look() is None and bench.chosen == [1]


def test_an_intent_that_needs_no_fact_is_chosen_without_reading() -> None:
    bench = waiting(READING)
    bench.nothing_to_read = True
    assert bench.look() is None and bench.chosen == [1] and bench.prepared == []


@pytest.mark.parametrize("over", [{"dedup_key": "une-autre"}, {"body": {"x": 1}}], ids=["autre-cle", "illisible"])
def test_a_message_that_is_not_an_intent_is_chosen_without_reading(over: dict[str, Any]) -> None:
    """Le pas « intention » le rend à la file, qui l'écarte au dernier essai."""
    bench = Bench()
    bench.memory.ready = [Queue.message(intent(), message_id=7, **over)]
    assert bench.look() is None and bench.chosen == [7] and bench.prepared == []


def test_an_intent_that_has_waited_enough_is_chosen_without_its_facts() -> None:
    bench = waiting(*[READING] * 3)
    assert bench.look() is Intake.EMPTY
    bench.clock.advance(40)
    assert bench.look() is None and bench.chosen == [1]


def test_a_series_of_refusals_ends_when_facts_are_ready() -> None:
    """Le journal compte les attentes finies de suite sans faits. Une intention prête à temps le remet à zéro."""
    bench = Bench(*[intent(created_at=NOW, expires_at=NOW + timedelta(minutes=10)) for _ in range(3)])
    bench.answers = [READING, READING, READY, READING, READING]
    with capture_logs() as logs:
        for _ in range(len(bench.answers)):
            if bench.look() is None:
                bench.queue.claim("control")
            bench.clock.advance(40)
    assert bench.chosen == [1, 2, 3]
    assert [line["in_a_row"] for line in logs if line["event"] == "xm_entry_wait.over"] == [1, 1]


@pytest.mark.parametrize("answer", list(Prepared))
def test_a_cut_during_the_reading_chooses_nothing(answer: Prepared) -> None:
    """Même assez attendu, et même si tout semble lu : l'étape finit en levant la coupure."""
    bench = waiting(READING, answer)
    assert bench.look() is Intake.EMPTY
    bench.clock.advance(40)
    bench.cut_while_reading = True
    assert bench.look() is Intake.EMPTY and bench.chosen == []
    assert isinstance(bench.watch.worst(), BaseLostError)


def test_a_cut_noted_before_the_reading_reads_nothing() -> None:
    bench = waiting()

    def noted(_wanted: TradeIntent) -> bool:
        bench.watch.note(BaseLostError("base"))
        return False

    bench.next._nothing_to_read = noted
    assert bench.look() is Intake.EMPTY and bench.prepared == [] and bench.chosen == []


@pytest.mark.parametrize("error", [QueueError("file"), caused(QueueError("file"), CUT)], ids=["lente", "perdue"])
def test_a_queue_that_cannot_be_read_is_not_an_empty_queue(error: Exception) -> None:
    bench = waiting()
    bench.looked.look_error = error
    assert bench.look() is Intake.FAILED and bench.prepared == [] and bench.chosen == []
    assert bench.watch.cut() is (error.__cause__ is not None)


def test_an_outcome_that_cannot_be_read_chooses_nothing() -> None:
    bench = waiting()
    bench.unread = EntryOutcomeError("lecture")
    assert bench.look() is Intake.FAILED and bench.prepared == [] and bench.chosen == []


def test_a_defect_goes_up_under_its_own_name() -> None:
    bench = waiting()
    bench.unread = KeyError("défaut")
    with pytest.raises(KeyError):
        bench.look()


# --- la file choisie --------------------------------------------------------------------------------------------------


def test_nothing_is_claimed_without_a_choice() -> None:
    bench = waiting()
    assert bench.queue.claim("control") == [] and len(bench.memory.ready) == 2


def test_a_choice_serves_only_once() -> None:
    """Même si le message revient en tête de file : il se regarde de nouveau avant de se réclamer."""
    bench = waiting()
    bench.queue.choose(1)
    [message] = bench.queue.claim("control")
    bench.memory.ready.insert(0, message)
    assert bench.queue.claim("control") == [] and bench.memory.ready[0] is message


def test_a_failed_claim_forgets_the_choice() -> None:
    bench = waiting()
    bench.queue.choose(1)
    bench.memory.claim_error = QueueError("file")
    with pytest.raises(QueueError):
        bench.queue.claim("control")
    bench.memory.claim_error = None
    assert bench.queue.claim("control") == []


def test_a_message_that_is_gone_is_not_replaced_by_another() -> None:
    bench = waiting()
    bench.queue.choose(1)
    bench.memory.ready.pop(0)
    assert bench.queue.claim("control") == [] and len(bench.memory.ready) == 1


@pytest.mark.parametrize("name", ["first", "claim_this", "ack", "fail"])
def test_each_access_to_the_queue_notes_a_cut(name: str, monkeypatch: pytest.MonkeyPatch) -> None:
    bench = waiting()
    message = bench.memory.ready[0]
    error = caused(QueueError("file"), CUT)

    def broken(*_asked: object, **_named: object) -> None:
        raise error

    monkeypatch.setattr(bench.looked, name, broken)
    queue = ChosenQueue(bench.looked, bench.watch)
    queue.choose(1)
    asked: dict[str, Callable[[], object]] = {
        "first": queue.first,
        "claim_this": lambda: queue.claim("control"),
        "ack": lambda: queue.ack(message),
        "fail": lambda: queue.fail(message, "motif"),
    }
    with pytest.raises(QueueError):
        asked[name]()
    assert isinstance(bench.watch.worst(), BaseLostError)
