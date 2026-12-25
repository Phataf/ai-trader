"""Issues inconnues d'un compte XM (``mt5.xm_settling``) : la question posée, son rythme, et ce qui s'écrit."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy.exc import OperationalError
from structlog.testing import capture_logs

from tests.dispatch_support import cancelling, closing, entry, moving_stop, partial_closing, pending_entry
from tests.factories import NOW
from tests.fake_broker_support import make_broker
from tests.mt5_support import AuditTrail
from traderia.control.proof_schedule import ProofSchedule
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import BrokerDisconnectedError, FixedClock
from traderia.mt5 import xm_settling
from traderia.mt5.dispatch import Command, settled_status
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.mt5.reconcile import OutstandingBook, ReconcileQuery, ReconcileResult, ReconcileStatus
from traderia.mt5.xm_settling import XmOutcomes, XmQueries
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

UNKNOWN, SKEW, HOUR = CommandStatus.UNKNOWN, timedelta(seconds=5), 3600
PROOFS = ReconcileStatus
PASS = 2.0
OPEN = {CommandStatus.SENDING, UNKNOWN, None}


class Bench:
    def __init__(self, *commands: Command, status: CommandStatus | None = UNKNOWN) -> None:
        self.clock, self.now = FixedClock(NOW), 1000.0
        self.commands = {command.command_id: command for command in commands}
        self.states: dict[UUID, CommandStatus | None] = dict.fromkeys(self.commands, status)
        self.lists: dict[UUID, frozenset[int] | None] = {}
        self.pairs: set[tuple[int, int]] = set()  # (ticket, identifiant), tels que la base les garde
        self.pairs_failure: Exception | None = None
        self.offset: int | None = 2 * HOUR
        self.book = OutstandingBook(AuditTrail())
        self.settled: list[UUID] = []
        self.failure: Exception | None = None  # de l'écriture d'une issue
        self.unreadable: set[UUID] = set()
        self.queries = XmQueries(
            numbers_before=self.numbers_before,
            recorded=self.recorded,
            server_offset=lambda: self.offset,
            clock_skew=SKEW,
        )
        self.outcomes = XmOutcomes(
            account_ref="xm-demo-a",
            unsettled=lambda _ref: {key: state for key, state in self.states.items() if state in OPEN},
            status=self.states.get,
            command=self.command,
            query=self.queries,
            settle=self.settle,
            broker=make_broker(self.clock),
            outstanding=self.book,
            schedule=ProofSchedule(lambda: self.now),
            clock=self.clock,
        )

    def numbers_before(self, command_ids: Iterable[UUID]) -> Mapping[UUID, frozenset[int] | None]:
        return {one: self.lists[one] for one in command_ids if one in self.lists}

    def recorded(self, account_ref: str, numbers: frozenset[int]) -> frozenset[tuple[int, int]]:
        assert account_ref == "xm-demo-a"
        if self.pairs_failure is not None:
            raise self.pairs_failure
        return frozenset(pair for pair in self.pairs if numbers & set(pair))

    def command(self, command_id: UUID) -> Command | None:
        if command_id in self.unreadable:
            raise CommandJournalError("lecture")
        return self.commands.get(command_id)

    def settle(self, command: Command, result: ReconcileResult) -> CommandStatus:
        if self.failure is not None:
            raise self.failure
        self.settled.append(command.command_id)
        self.states[command.command_id] = settled_status(result)
        return settled_status(result)

    def passes(self, seconds: float) -> None:
        until = self.now + seconds
        while self.now < until:
            self.outcomes.run()
            self.now += PASS


class Broker:
    """Ce que le courtier répond, et ce qu'on lui a demandé."""

    def __init__(self) -> None:
        self.answer = PROOFS.NO_TRACE
        self.errors: dict[str, Exception] = {}  # par commentaire de commande
        self.asked: list[ReconcileQuery] = []
        self.places: int | None = None  # questions que le quota permet encore ; ``None`` : sans limite

    def __call__(self, _reader: object, query: ReconcileQuery) -> ReconcileResult:
        if self.places == 0:
            raise QuotaBusyError("historique")
        self.places = None if self.places is None else self.places - 1
        self.asked.append(query)
        if query.comment in self.errors:
            raise self.errors[query.comment]
        return ReconcileResult(self.answer, query, filled_volume=query.volume, final=True)


@pytest.fixture
def broker(monkeypatch: pytest.MonkeyPatch) -> Broker:
    fake = Broker()
    monkeypatch.setattr(xm_settling, "reconcile", fake)
    return fake


# --- la question ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("offset", [0, 2 * HOUR, 3 * HOUR, -5 * HOUR])
@pytest.mark.parametrize("shift", [-HOUR, 0, HOUR], ids=["heure-d-hiver", "meme-heure", "heure-d-ete"])
def test_the_period_holds_the_order_even_if_the_server_changed_its_hour(offset: int, shift: int) -> None:
    """``shift`` : ce que l'heure du serveur a gagné depuis l'envoi."""
    command = closing()
    bench = Bench(command)
    bench.offset = offset
    query = bench.queries(command)
    assert query is not None
    sent = int(command.created_at.timestamp()) + offset - shift
    assert query.window_start < sent < query.window_end


@pytest.mark.parametrize("offset", [-12 * HOUR, 0, 14 * HOUR])
def test_an_unknown_server_hour_covers_every_possible_one(offset: int) -> None:
    command = closing()
    bench = Bench(command)
    bench.offset = None
    query = bench.queries(command)
    assert query is not None
    sent = int(command.created_at.timestamp()) + offset
    assert query.window_start < sent < query.window_end


def test_a_known_hour_keeps_the_period_short() -> None:
    command = closing()
    query = Bench(command).queries(command)
    assert query is not None
    lived = (command.expires_at - command.created_at).total_seconds()
    assert query.window_end - query.window_start < lived + 2 * HOUR + 60


@pytest.mark.parametrize("known", [frozenset({5}), frozenset[int](), None], ids=["une", "aucune", "sans-liste"])
def test_the_list_before_the_send_is_that_of_the_journal(known: frozenset[int] | None) -> None:
    command = entry()
    bench = Bench(command)
    bench.lists[command.command_id] = known
    query = bench.queries(command)
    assert query is not None and query.tickets_before == known


def test_no_list_is_never_an_empty_one() -> None:
    """Commande absente du journal des listes, ou sortie : « inconnue », jamais « rien n'était ouvert »."""
    for command in (entry(), closing(), partial_closing()):
        query = Bench(command).queries(command)
        assert query is not None and query.tickets_before is None


@pytest.mark.parametrize("make", [closing, partial_closing])
def test_a_close_names_every_identifier_its_position_may_carry(make: Callable[[], ManagementCommand]) -> None:
    command = make()
    ticket = command.position_ticket
    assert ticket is not None
    bench = Bench(command)
    query = bench.queries(command)
    assert query is not None and query.position_identifiers == frozenset({ticket})  # aucun changement écrit
    bench.pairs = {(ticket, 900), (901, ticket), (902, 900)}  # seul le premier est ce ticket
    query = bench.queries(command)
    assert query is not None and query.position_identifiers == frozenset({ticket, 900})


def test_an_entry_names_no_position() -> None:
    command = entry()
    bench = Bench(command)
    bench.pairs_failure = CommandJournalError("lecture")  # jamais demandée pour une entrée
    query = bench.queries(command)
    assert query is not None and query.position_identifiers is None


def test_a_close_whose_position_cannot_be_read_is_not_asked(broker: Broker) -> None:
    """Sans ces numéros, un stop touché ailleurs ferait douter pour toujours : la question attend le passage suivant."""
    command = closing()
    bench = Bench(command)
    bench.pairs_failure = OperationalError("SELECT", {}, OSError("base coupée"))  # telle que la base la lève
    read = bench.outcomes.run()
    assert not read.settled and read.unread == {command.command_id} and broker.asked == []
    bench.pairs_failure, broker.answer = None, PROOFS.FILLED
    assert bench.outcomes.run().settled


@pytest.mark.parametrize("make", [pending_entry, moving_stop, cancelling])
def test_what_executes_nothing_has_no_question(make: Callable[[], Command]) -> None:
    command = make()
    assert Bench(command).queries(command) is None


# --- le règlement -----------------------------------------------------------------------------------------------------


def test_nothing_unknown_is_settled(broker: Broker) -> None:
    assert Bench().outcomes.run().settled and broker.asked == []


def test_a_proven_outcome_is_written_then_freed(broker: Broker) -> None:
    broker.answer = PROOFS.FILLED
    command = closing()
    bench = Bench(command)
    assert bench.outcomes.run().settled
    assert bench.settled == [command.command_id] and not bench.book.blocking


def test_no_trace_never_proves_that_nothing_left(broker: Broker) -> None:
    bench = Bench(closing())
    bench.passes(3600)
    assert bench.settled == [] and bench.book.blocking


def test_a_restart_days_later_asks_for_the_same_period(broker: Broker) -> None:
    """Sinon, chaque stop touché depuis l'envoi s'ajouterait aux réponses possibles."""
    command = closing()
    Bench(command).outcomes.run()
    late = Bench(command)
    late.clock.advance(3 * 24 * HOUR)
    late.outcomes.run()
    first, second = broker.asked
    assert (first.window_start, first.window_end) == (second.window_start, second.window_end)


def test_exits_come_before_entries(broker: Broker) -> None:
    broker.answer = PROOFS.FILLED
    opened, closed = entry(), closing()
    bench = Bench(opened, closed)
    assert bench.outcomes.run().settled
    assert bench.settled == [closed.command_id, opened.command_id]


def test_one_failure_does_not_hold_the_others_and_is_told(broker: Broker) -> None:
    broker.answer = PROOFS.FILLED
    missing, closed = entry(), closing()
    bench = Bench(missing, closed)
    bench.unreadable.add(missing.command_id)
    found = bench.outcomes.run()
    assert [type(error) for error in found.failures] == [CommandJournalError] and not found.settled
    assert bench.settled == [closed.command_id]


def test_an_entry_in_failure_never_says_that_a_close_was_not_read(broker: Broker) -> None:
    """Le courtier ne répond pas pour l'entrée ; la fermeture, elle, a été relue, sans preuve."""
    opened, closed = entry(), closing()
    bench = Bench(opened, closed)
    broker.errors[opened.comment] = BrokerDisconnectedError("liaison")
    found = bench.outcomes.run()
    assert found.unread == frozenset()
    assert [type(error) for error in found.failures] == [BrokerDisconnectedError]


@pytest.mark.parametrize("case", ["courtier", "base", "mise-de-cote"])
def test_a_close_not_read_again_is_named(broker: Broker, case: str) -> None:
    first, second = closing(), closing()
    bench = Bench(first, second)
    if case == "courtier":
        broker.errors[first.comment] = BrokerDisconnectedError("liaison")
    elif case == "base":
        bench.unreadable.add(first.command_id)
    else:
        bench.states[first.command_id] = CommandStatus.SENDING
    assert bench.outcomes.run().unread == {first.command_id}


def test_a_busy_quota_is_not_a_failure_and_settles_nothing(broker: Broker) -> None:
    closed = closing()
    bench = Bench(closed)
    broker.errors[closed.comment] = QuotaBusyError("historique")
    found = bench.outcomes.run()
    assert (found.settled, found.unread, found.failures) == (False, frozenset(), ())


def test_every_failure_is_returned(broker: Broker) -> None:
    """L'appelant lève la plus grave (``XmFailures.worst``)."""
    broker.answer = PROOFS.FILLED
    missing = entry()
    bench = Bench(missing, closing())
    bench.unreadable.add(missing.command_id)
    bench.failure = KeyError("défaut")
    assert {type(error) for error in bench.outcomes.run().failures} == {CommandJournalError, KeyError}


@pytest.mark.parametrize("make", [moving_stop, cancelling])
def test_what_another_step_settles_is_said_once(broker: Broker, make: Callable[[], Command]) -> None:
    bench = Bench(make())
    with capture_logs() as logs:
        assert not bench.outcomes.run().settled
        assert not bench.outcomes.run().settled
    assert [log["event"] for log in logs] == ["xm_settling.not_reconcilable"]
    assert broker.asked == []


@pytest.mark.parametrize("status", [CommandStatus.SENDING, None], ids=["j-envoie", "suite-abimee"])
def test_what_waits_for_a_rebuild_is_never_settled_here(broker: Broker, status: CommandStatus | None) -> None:
    bench = Bench(closing(), status=status)
    assert not bench.outcomes.run().settled and broker.asked == []


def test_a_broken_link_writes_nothing(broker: Broker) -> None:
    closed = closing()
    broker.errors[closed.comment] = BrokerDisconnectedError("liaison")
    bench = Bench(closed)
    assert [type(error) for error in bench.outcomes.run().failures] == [BrokerDisconnectedError]
    assert bench.settled == [] and bench.book.blocking


# --- chacune son tour ------------------------------------------------------------------------------------------------


def asked_in(bench: Bench, broker: Broker, *, places: int) -> set[str]:
    """Les commandes relues pendant un passage où le quota permet ``places`` questions."""
    broker.places = places
    broker.asked.clear()
    bench.outcomes.run()
    return {query.comment for query in broker.asked}


def test_a_close_held_by_the_quota_comes_first_at_the_next_pass(broker: Broker) -> None:
    first, second, third = closing(), closing(), closing()
    bench = Bench(first, second, third)
    assert asked_in(bench, broker, places=2) == {first.comment, second.comment}
    assert asked_in(bench, broker, places=2) == {third.comment, first.comment}
    assert asked_in(bench, broker, places=2) == {second.comment, third.comment}


def test_no_close_is_ever_left_behind(broker: Broker) -> None:
    """Le quota le plus rare : une question par passage, pour quatre fermetures."""
    closes = [closing() for _ in range(4)]
    bench = Bench(*closes)
    seen = [asked_in(bench, broker, places=1) for _ in range(8)]
    assert seen == [{one.comment} for one in (*closes, *closes)]


def test_a_close_that_cannot_be_read_never_takes_the_place_of_the_others(broker: Broker) -> None:
    """Elle use le quota à chaque essai : la suivante passe donc avant elle."""
    unreadable, second = closing(), closing()
    bench = Bench(unreadable, second)
    broker.errors[unreadable.comment] = BrokerDisconnectedError("liaison")
    assert asked_in(bench, broker, places=1) == {unreadable.comment}
    assert asked_in(bench, broker, places=1) == {second.comment}


def test_every_entry_is_read_in_turn_too(broker: Broker) -> None:
    entries = [entry() for _ in range(3)]
    bench = Bench(*entries)
    seen = asked_in(bench, broker, places=2)
    bench.now += 60
    assert len(seen) == 2 and seen | asked_in(bench, broker, places=2) == {one.comment for one in entries}


def test_a_close_never_waits_behind_an_entry(broker: Broker) -> None:
    opened, first, second = entry(), closing(), closing()
    bench = Bench(opened, first, second)
    for _ in range(3):
        assert asked_in(bench, broker, places=2) == {first.comment, second.comment}


def test_a_settled_close_is_forgotten(broker: Broker) -> None:
    """Rien ne s'accumule pendant une longue session."""
    command = closing()
    bench = Bench(command)
    broker.answer = PROOFS.FILLED
    assert bench.outcomes.run().settled and bench.outcomes.run().settled
    assert not bench.outcomes._asked


# --- le rythme --------------------------------------------------------------------------------------------------------


def test_a_close_without_answer_is_read_at_every_pass(broker: Broker) -> None:
    Bench(closing()).passes(60)
    assert len(broker.asked) == 30


def test_an_entry_without_answer_is_read_less_and_less(broker: Broker) -> None:
    bench = Bench(entry())
    bench.passes(600)
    assert 8 <= len(broker.asked) <= 14  # 10, 20 et 40 secondes, puis une fois par minute


def test_a_new_unknown_entry_is_read_at_once(broker: Broker) -> None:
    bench, second = Bench(entry()), entry()
    bench.passes(120)
    before = len(broker.asked)
    bench.commands[second.command_id], bench.states[second.command_id] = second, UNKNOWN
    bench.outcomes.run()
    assert len(broker.asked) == before + 2


def test_a_contradiction_between_journal_and_broker_is_spaced_too(broker: Broker) -> None:
    command = entry()
    bench = Bench(command)
    bench.outcomes.run()
    bench.states[command.command_id] = CommandStatus.FILLED  # écrite, sans confirmation
    broker.asked.clear()
    bench.passes(600)
    assert 8 <= len(broker.asked) <= 14 and bench.book.blocking
    broker.answer = PROOFS.FILLED
    bench.now += 60
    assert bench.outcomes.run().settled and not bench.book.blocking
