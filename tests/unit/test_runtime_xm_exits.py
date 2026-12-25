"""Les sorties d'un compte XM (``runtime.xm_exits``) : une lecture, chaque règle, et ce qu'un essai répond à la boucle.

Vrais : le carnet, les trois règles, les retards et la durée d'une coupure. Fictifs : la lecture du compte, l'envoi,
l'annulation d'un ordre, et la preuve d'origine.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from tests.factories import mandate
from tests.unit.test_control_service_emergency_exits import CLOSE_ALL, Journal, Stops, stop
from tests.unit.test_mt5_reconcile import MAGIC, order, position
from traderia.control.absence import PositionsSnapshot
from traderia.control.exits import IssuedExit
from traderia.control.position_identity import numbers_of
from traderia.control.risk.rules import RiskSettings
from traderia.control.unprotected import EntryRecord, KnownEntries
from traderia.control_service.base_outage import BaseOutage
from traderia.control_service.emergency_exits import EmergencyExits
from traderia.control_service.exit_alerts import DueSince, ExitAlerts, WaitCause
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.loop import DueExit
from traderia.control_service.mandate_exits import MandateExits, Undecided
from traderia.control_service.stop_exits import StopExits
from traderia.control_service.xm_loop import BaseLostError, ExitAct, TerminalLostError
from traderia.core.contracts import Mandate
from traderia.core.contracts.cycles import HoldingRules
from traderia.core.contracts.enums import CommandStatus, KillSwitchLevel, ManagementReason
from traderia.core.ids import uuid7
from traderia.core.ports import BrokerOrder, BrokerPosition, FixedClock
from traderia.mt5.attested_positions import UnprovenReadingError
from traderia.mt5.gateway import GatewayClosedError
from traderia.runtime.held_positions import ReadPosition
from traderia.runtime.opening_wait import OpeningWait
from traderia.runtime.xm_exits import ExitDoubt, ExitParts, XmExits
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_reading import AccountReading

pytestmark = pytest.mark.unit

A = "xm-demo-a"
R = ManagementReason
THURSDAY = datetime(2026, 12, 24, 12, 0, tzinfo=UTC)
OURS = position(11)
BARE = replace(position(12), stop_loss=None)
BY_HAND = replace(position(20), magic=0)
MINUTES = 60.0


def entry_of(held: BrokerPosition) -> EntryRecord:
    return EntryRecord(
        symbol=held.symbol, side=held.side, status=CommandStatus.FILLED, numbers=frozenset({held.identifier})
    )


class Cancels:
    """L'annulation des ordres d'ouverture en attente."""

    def __init__(self) -> None:
        self.asked: list[tuple[int, bool]] = []  # ordres vus, et arrêt demandé
        self.waiting: tuple[DueExit, ...] = ()
        self.acted: list[DueExit] = []
        self.error: Exception | None = None

    def decide(self, orders: Sequence[BrokerOrder], *, stopping: bool) -> bool:
        self.asked.append((len(orders), stopping))
        return True

    def due(self) -> tuple[DueExit, ...]:
        return self.waiting

    def act(self, due: DueExit) -> ExitAct:
        self.acted.append(due)
        if self.error is not None:
            raise self.error
        return ExitAct.TRIED


class Bench:
    def __init__(self) -> None:
        self.clock, self.now = FixedClock(THURSDAY), 1000.0
        self.held: tuple[BrokerPosition, ...] = (OURS,)
        self.orders: tuple[BrokerOrder, ...] = ()
        self.entries: list[EntryRecord] = [entry_of(OURS), entry_of(BARE)]
        self.read_error: Exception | None = None
        self.entries_unread = False
        self.reads = 0
        self.answer: tuple[bool, WaitCause | None] = (True, None)
        self.send_error: Exception | None = None
        self.mandate: Mandate | None = mandate()
        self.rule_error: Exception | None = None
        self.opened: datetime | None = THURSDAY
        self.locks = 0
        self.closed: set[str] = set()  # symboles sûrement fermés
        self.opening = OpeningWait(lambda symbol: symbol in self.closed)
        self.tries = 0
        self.proven = False
        self.stops, self.cancels, self.store = Stops(), Cancels(), Journal()
        self.recovery = ExitRecovery(self.store, self.clock, accounts=frozenset({A}))
        assert self.recovery.rebuild()
        self.alerts = ExitAlerts(
            A, unconfirmed=lambda: self.recovery.unconfirmed(A), clock=self.clock, monotonic=self.monotonic
        )
        parts = ExitParts(
            recovery=self.recovery,
            reader=self,
            sender=self,
            cancels=self.cancels,
            emergency=EmergencyExits(
                self.recovery,
                account_ref=A,
                stops=self.stops,
                copied=lambda _ref: stop(),
                close_by_ticket_proven=True,
                monotonic=self.monotonic,
            ),
            stops=StopExits(self.recovery, account_ref=A, magic=MAGIC, monotonic=self.monotonic),
            mandate=MandateExits(
                self.recovery,
                account_ref=A,
                magic=MAGIC,
                mandate=self.signed,
                settings=RiskSettings(),
                clock=self.clock,
            ),
            held=self.reduced,
            server_offset=lambda: 7200,
            hedging=lambda: True,
            origins=self,
            alerts=self.alerts,
            opening=self.opening,
            outage=BaseOutage(
                A,
                lock=self.lock,
                guardian_qualified=True,
                market_closed=lambda: False,
                weekend_ahead=lambda: False,
                monotonic=self.monotonic,
            ),
            failures=XmFailures(account_ref=A, lease_taken=lambda: False),
        )
        self.exits = XmExits(parts, account_ref=A, magic=MAGIC)

    # --- les pièces fictives

    def monotonic(self) -> float:
        return self.now

    def read(self) -> AccountReading:
        self.reads += 1
        if self.read_error is not None:
            raise self.read_error
        return AccountReading(
            entries=None if self.entries_unread else KnownEntries.of(self.entries),
            positions=self.held,
            orders=self.orders,
            snapshot=PositionsSnapshot(
                account_ref=A,
                reading_id=uuid7(),
                at=self.clock.now(),
                monotonic=self.now,
                tickets=frozenset(one.ticket for one in self.held),
                numbers=frozenset(numbers_of(one) for one in self.held),
            ),
        )

    def attempt(self, due: DueExit) -> tuple[bool, WaitCause | None]:
        self.tries += 1
        if self.send_error is not None:
            raise self.send_error
        key = due.alert_key
        assert key is not None
        if self.answer[1] is None:
            self.alerts.left(key)
        else:
            self.alerts.held_back(key, self.answer[1])
        return self.answer

    def signed(self) -> Mandate | None:
        if self.rule_error is not None:
            raise self.rule_error
        return self.mandate

    def reduced(self, positions: Iterable[BrokerPosition]) -> tuple[ReadPosition, ...]:
        return tuple(
            ReadPosition(position_ticket=one.ticket, magic=one.magic, opened_at=self.opened) for one in positions
        )

    def prove(self) -> bool:
        return self.proven

    def lock(self) -> tuple[str, ...]:
        self.locks += 1
        return ()

    # --- les gestes

    def later(self, seconds: float) -> None:
        self.clock.advance(seconds)
        self.now += seconds

    def look(self) -> bool:
        """Un passage, jusqu'aux sorties décidées."""
        self.later(2)
        self.exits.begin()
        return self.exits.read() and self.exits.decide()

    def owe(self) -> DueExit:
        """Une fermeture due, inscrite par la règle du stop absent."""
        self.held = (BARE,)
        self.look()
        assert self.look()
        return self.due()[0]

    def due(self) -> tuple[DueExit, ...]:
        found = self.exits.due()
        assert found is not None
        return found

    def causes(self) -> dict[DueSince, WaitCause]:
        return dict(self.alerts.why_waiting)

    def watched(self, seconds: float) -> None:
        """Des passages où la fermeture est réessayée, puis surveillée."""
        until = self.now + seconds
        while self.now < until:
            self.exits.begin()
            for due in self.due():
                self.exits.act(due)
            self.exits.watch(decided=True)
            self.later(10)


@pytest.fixture
def bench() -> Bench:
    return Bench()


# --- la lecture -------------------------------------------------------------------------------------------------------


def test_one_reading_serves_every_rule_of_the_pass(bench: Bench) -> None:
    assert bench.look() and bench.exits.settle_doubts() and bench.exits.cancel_resting_orders()
    assert bench.reads == 1
    assert bench.exits.doubts() == ()


def test_the_reading_of_the_pass_before_decides_nothing(bench: Bench) -> None:
    assert bench.look()
    bench.exits.begin()
    assert not bench.exits.decide()
    assert not bench.exits.cancel_resting_orders()
    assert bench.exits.positions() == ()
    assert ExitDoubt.POSITIONS_UNREAD in bench.exits.doubts()


def test_a_doubtful_reading_fails_the_step(bench: Bench) -> None:
    bench.read_error = UnprovenReadingError("marge")
    assert not bench.look()
    assert bench.exits.doubts() == (ExitDoubt.POSITIONS_UNREAD, ExitDoubt.STOP_NOT_CONFIRMED)


def test_unreadable_entries_hold_no_exit_already_due(bench: Bench) -> None:
    due = bench.owe()
    bench.entries_unread = True
    bench.later(2)
    bench.exits.begin()
    assert bench.exits.read()
    assert bench.due() == (due,) and bench.exits.act(due) is ExitAct.TRIED
    assert ExitDoubt.ENTRIES_UNREAD in bench.exits.doubts()


def test_unreadable_entries_hold_neither_the_emergency_stop_nor_the_mandate(bench: Bench) -> None:
    bench.entries_unread = True
    bench.mandate = mandate(holding=HoldingRules(max_holding_days=0))
    assert bench.look()
    assert [due.position_ticket for due in bench.due()] == [OURS.ticket]
    bench.held = (OURS, BY_HAND)
    bench.stops.level = CLOSE_ALL
    assert bench.look()
    assert {due.position_ticket for due in bench.due()} == {OURS.ticket, BY_HAND.ticket}


def test_a_missing_stop_is_not_judged_without_the_entries(bench: Bench) -> None:
    """Une fermeture peut manquer : l'étape échoue. La lecture compte quand même pour l'une des deux."""
    bench.held, bench.entries_unread = (BARE,), True
    assert not bench.look()
    assert not bench.look()
    assert bench.due() == ()
    bench.entries_unread = False
    assert bench.look()
    assert [due.position_ticket for due in bench.due()] == [BARE.ticket]


def test_unreadable_entries_close_the_entries_and_say_nothing_false(bench: Bench) -> None:
    bench.entries_unread = True
    assert bench.look()  # chaque position a son stop : aucune fermeture ne peut manquer
    assert bench.exits.doubts() == (ExitDoubt.ENTRIES_UNREAD, ExitDoubt.STOP_NOT_CONFIRMED)


def test_an_end_not_written_holds_no_exit(bench: Bench) -> None:
    """La fin d'une sortie ne s'écrit pas : les entrées se ferment, et les autres sorties continuent."""
    first = bench.owe()
    bench.held = ()
    bench.look()
    bench.store.broken = True
    bench.later(10)
    assert bench.exits.read()
    assert ExitDoubt.BOOK_UNWRITTEN in bench.exits.doubts()
    assert bench.due() == (first,)
    bench.store.broken = False
    bench.later(10)
    assert bench.exits.read() and bench.due() == ()
    assert ExitDoubt.BOOK_UNWRITTEN not in bench.exits.doubts()


# --- les décisions ----------------------------------------------------------------------------------------------------


def test_an_unread_emergency_stop_does_not_hide_a_missing_stop(bench: Bench) -> None:
    bench.stops.level = None
    bench.held = (BARE,)
    assert not bench.look()
    assert not bench.look()
    assert [due.position_ticket for due in bench.due()] == [BARE.ticket]


def test_a_broken_rule_is_raised_after_the_others(bench: Bench) -> None:
    bench.rule_error = KeyError("défaut")
    bench.stops.level = CLOSE_ALL
    bench.exits.begin()
    assert bench.exits.read()
    with pytest.raises(KeyError):
        bench.exits.decide()
    assert [due.position_ticket for due in bench.due()] == [OURS.ticket]
    assert bench.cancels.asked == [(0, False)]  # la règle qui suit la panne


def test_the_emergency_stop_closes_foreign_positions_too(bench: Bench) -> None:
    bench.stops.level = KillSwitchLevel.CLOSE_ALL_AND_LOCK
    bench.held = (OURS, BY_HAND)
    assert bench.look()
    assert {due.position_ticket for due in bench.due()} == {OURS.ticket, BY_HAND.ticket}


def test_a_foreign_position_closes_entries_and_nothing_else(bench: Bench) -> None:
    bench.held = (OURS, BY_HAND)
    assert bench.look()
    assert bench.exits.doubts() == (ExitDoubt.FOREIGN_POSITION,)
    assert bench.due() == ()


@pytest.mark.parametrize("case", ["sans-mandat", "heure-refusee"])
def test_what_the_mandate_cannot_say_is_a_doubt_not_a_failure(bench: Bench, case: str) -> None:
    if case == "sans-mandat":
        bench.mandate = None
        doubt = Undecided.NO_MANDATE
    else:
        bench.mandate = mandate(holding=HoldingRules(max_holding_days=5))
        bench.opened = None
        doubt = Undecided.HOLDING_UNKNOWN
    assert bench.look()
    assert bench.exits.doubts() == (doubt,)


def test_an_exit_absent_from_the_book_is_a_failure(bench: Bench) -> None:
    bench.mandate = mandate(holding=HoldingRules(max_holding_days=0))
    bench.store.broken = True
    assert not bench.look()


def test_a_position_no_entry_explains_closes_entries(bench: Bench) -> None:
    bench.entries.clear()
    assert bench.look()
    assert bench.exits.doubts() == (ExitDoubt.UNEXPLAINED_POSITION,)


def test_a_requested_stop_is_remembered(bench: Bench) -> None:
    bench.orders = (order(5, done=False),)
    assert bench.look()
    assert bench.exits.cancel_resting_orders()
    assert bench.look()
    assert bench.cancels.asked == [(1, False), (1, True), (1, True)]


# --- un essai ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "act"),
    [
        ((True, None), ExitAct.TRIED),
        ((True, WaitCause.OTHER), ExitAct.TRIED),  # refusée par le courtier, ou plus due
        ((True, WaitCause.POSITION_DOUBT), ExitAct.WAITS),
        ((False, WaitCause.POSITION_DOUBT), ExitAct.WAITS),
        ((False, WaitCause.MARKET_CLOSED), ExitAct.WAITS),
        ((False, WaitCause.NO_PRICE), ExitAct.WAITS),
        ((False, WaitCause.QUOTA_BUSY), ExitAct.WAITS),
        ((True, WaitCause.NEXT_TRY), ExitAct.BLOCKED),  # après un redémarrage, personne ne sait pourquoi
        ((False, WaitCause.OTHER), ExitAct.BLOCKED),  # ni signature, ni spécification
        ((False, WaitCause.BROKER_DOWN), ExitAct.BLOCKED),
        ((False, WaitCause.BASE_SLOW), ExitAct.BLOCKED),
        ((True, WaitCause.BASE_DOWN), ExitAct.BLOCKED),  # « j'envoie » n'a pas pu s'écrire
    ],
)
def test_what_an_attempt_tells_the_loop(bench: Bench, answer: tuple[bool, WaitCause | None], act: ExitAct) -> None:
    due = bench.owe()
    bench.answer = answer
    assert bench.exits.act(due) is act


def test_a_close_refused_market_closed_waits_for_the_opening_and_sends_nothing(bench: Bench) -> None:
    due = bench.owe()
    bench.closed, bench.answer = {BARE.symbol}, (False, WaitCause.MARKET_CLOSED)
    assert bench.exits.act(due) is ExitAct.WAITS and bench.tries == 1  # un premier essai part toujours
    for _ in range(40):
        bench.later(60)
        assert bench.look()
        assert bench.exits.act(due) is ExitAct.WAITS
        bench.exits.watch(decided=True)
    assert bench.tries == 1 and set(bench.alerts.why_waiting.values()) == {WaitCause.MARKET_CLOSED}
    bench.closed, bench.answer = set(), (True, None)
    assert bench.exits.act(due) is ExitAct.TRIED and bench.tries == 2


@pytest.mark.parametrize("case", ["horaire-inconnu", "position-non-relue", "autre-refus"])
def test_without_a_sure_closing_the_spaced_tries_go_on(bench: Bench, case: str) -> None:
    due = bench.owe()
    bench.closed = set() if case == "horaire-inconnu" else {BARE.symbol}
    bench.answer = (True, WaitCause.OTHER) if case == "autre-refus" else (False, WaitCause.MARKET_CLOSED)
    if case == "position-non-relue":
        bench.exits.begin()
    for count in (1, 2, 3):
        bench.exits.act(due)
        assert bench.tries == count


def test_a_previous_close_blocks_until_its_answer_is_read_in_this_pass(bench: Bench) -> None:
    due = bench.owe()
    bench.answer = (True, WaitCause.PREVIOUS_UNSETTLED)
    assert bench.exits.act(due) is ExitAct.BLOCKED
    bench.exits.outcomes_read()
    assert bench.exits.act(due) is ExitAct.WAITS
    assert bench.look()
    assert bench.exits.act(due) is ExitAct.BLOCKED


def test_only_the_close_whose_answer_was_not_read_stays_blocked(bench: Bench) -> None:
    due = bench.owe()
    book = bench.recovery.book
    assert book is not None and due.position_ticket is not None
    mine, other = uuid7(), uuid7()
    book.issued(
        A, due.position_ticket, IssuedExit(command_id=mine, expires_at=bench.clock.now()), now=bench.clock.now()
    )
    bench.answer = (True, WaitCause.PREVIOUS_UNSETTLED)
    for unread, act in (({other}, ExitAct.WAITS), ({mine}, ExitAct.BLOCKED), ({mine, other}, ExitAct.BLOCKED)):
        bench.exits.outcomes_read(frozenset(unread))
        assert bench.exits.act(due) is act


def test_an_exit_that_waits_for_a_close_it_does_not_carry_stays_blocked_in_doubt(bench: Bench) -> None:
    """La fermeture attendue a été notée sous une autre sortie, et l'une d'elles n'a pas été relue."""
    due = bench.owe()
    bench.answer = (False, WaitCause.PREVIOUS_UNSETTLED)
    bench.exits.outcomes_read(frozenset({uuid7()}))
    assert bench.exits.act(due) is ExitAct.BLOCKED


@pytest.mark.parametrize(
    ("first", "act"),
    [
        ((False, WaitCause.OTHER), ExitAct.BLOCKED),  # clé, signature, préparation impossible
        ((True, WaitCause.BASE_DOWN), ExitAct.BLOCKED),
        ((True, WaitCause.OTHER), ExitAct.TRIED),  # refusée par le courtier
        ((False, WaitCause.NO_PRICE), ExitAct.WAITS),
        ((True, None), ExitAct.TRIED),  # partie, puis refusée d'après la relecture
    ],
)
def test_the_answer_of_the_last_try_lasts_until_the_next(
    bench: Bench, first: tuple[bool, WaitCause | None], act: ExitAct
) -> None:
    """Trois minutes de pauses et d'essais : l'état ne change pas entre deux essais."""
    due = bench.owe()
    seen: set[ExitAct] = set()
    for _ in range(3):
        bench.answer = first
        seen.add(bench.exits.act(due))
        bench.answer = (True, WaitCause.NEXT_TRY)
        for _ in range(30):
            bench.later(2)
            bench.exits.begin()
            assert bench.exits.read()
            bench.exits.outcomes_read()
            seen.add(bench.exits.act(due))
            bench.exits.watch(decided=True)
    assert seen == {act}


def test_waiting_for_an_answer_does_not_forget_the_last_try(bench: Bench) -> None:
    due = bench.owe()
    bench.answer = (True, None)
    assert bench.exits.act(due) is ExitAct.TRIED
    bench.answer = (True, WaitCause.PREVIOUS_UNSETTLED)
    assert bench.exits.act(due) is ExitAct.BLOCKED  # pas relue
    bench.answer = (True, WaitCause.NEXT_TRY)
    assert bench.exits.act(due) is ExitAct.TRIED


@pytest.mark.parametrize(
    ("error", "cause"),
    [(TerminalLostError("liaison"), WaitCause.BROKER_DOWN), (BaseLostError("coupure"), WaitCause.BASE_DOWN)],
)
def test_an_interruption_goes_up_and_leaves_its_cause(bench: Bench, error: Exception, cause: WaitCause) -> None:
    due = bench.owe()
    bench.send_error = error
    with pytest.raises(type(error)):
        bench.exits.act(due)
    bench.exits.watch(decided=True)
    assert list(bench.causes().values()) == [cause]


def test_a_known_failure_of_the_sending_blocks_only_this_exit(bench: Bench) -> None:
    due = bench.owe()
    bench.send_error = GatewayClosedError("fermée")
    assert bench.exits.act(due) is ExitAct.BLOCKED


def test_a_known_failure_of_a_cancellation_blocks_only_it(bench: Bench) -> None:
    cancel = DueExit(position_ticket=None, order_ticket=5, due_since=THURSDAY)
    bench.cancels.waiting, bench.cancels.error = (cancel,), GatewayClosedError("fermée")
    due = bench.owe()
    assert bench.exits.act(cancel) is ExitAct.BLOCKED
    assert bench.exits.act(due) is ExitAct.TRIED


def test_a_resting_order_leaves_by_its_own_path(bench: Bench) -> None:
    cancel = DueExit(position_ticket=None, order_ticket=5, due_since=THURSDAY)
    bench.cancels.waiting = (cancel,)
    assert bench.look()
    assert bench.due() == (cancel,)
    assert bench.exits.act(cancel) is ExitAct.TRIED and bench.cancels.acted == [cancel]
    assert ExitDoubt.EXIT_DUE in bench.exits.doubts()


def test_a_cancellation_refused_market_closed_waits_for_the_opening_too(bench: Bench) -> None:
    resting = order(5, done=False)
    cancel = DueExit(position_ticket=None, order_ticket=resting.ticket, due_since=THURSDAY)
    bench.orders, bench.cancels.waiting, bench.closed = (resting,), (cancel,), {resting.symbol}
    assert bench.look()
    bench.opening.refused(cancel)
    assert bench.exits.act(cancel) is ExitAct.WAITS and bench.cancels.acted == []
    bench.closed = set()
    assert bench.exits.act(cancel) is ExitAct.TRIED and bench.cancels.acted == [cancel]


# --- le compte vide ---------------------------------------------------------------------------------------------------


def test_an_empty_account_takes_two_readings_after_the_last_send(bench: Bench) -> None:
    bench.held = ()
    assert bench.look() and not bench.exits.proven_flat
    bench.later(10)
    assert bench.look() and bench.exits.proven_flat
    bench.exits.sending()
    assert not bench.exits.proven_flat
    assert bench.look() and not bench.exits.proven_flat


@pytest.mark.parametrize("case", ["lecture-manquee", "base-perdue", "position"])
def test_a_gap_between_the_two_readings_restarts_the_proof(bench: Bench, case: str) -> None:
    bench.held = ()
    assert bench.look()
    if case == "lecture-manquee":
        bench.read_error = UnprovenReadingError("marge")
        bench.look()
        bench.read_error = None
    elif case == "base-perdue":
        bench.exits.base_lost(account_proven=True)
    else:
        bench.held = (OURS,)
        assert bench.look()
        bench.held = ()
    bench.later(10)
    assert bench.look() and not bench.exits.proven_flat
    bench.later(10)
    assert bench.look() and bench.exits.proven_flat


# --- la base ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cause", "locks"),
    [(WaitCause.BASE_SLOW, 1), (WaitCause.PREVIOUS_UNSETTLED, 0), (WaitCause.MARKET_CLOSED, 0)],
)
def test_only_a_close_the_base_holds_counts_towards_the_limit(bench: Bench, cause: WaitCause, locks: int) -> None:
    bench.owe()
    bench.answer = (True, cause)
    bench.watched(14 * MINUTES)
    assert bench.locks == 0
    bench.watched(2 * MINUTES)
    assert bench.locks == locks


def test_the_pause_between_two_tries_does_not_stop_the_count(bench: Bench) -> None:
    """« J'envoie » ne s'écrit pas ; l'essai suivant attend une minute. C'est toujours la base qui la retient."""
    bench.owe()
    for _ in range(16):
        bench.answer = (True, WaitCause.BASE_DOWN)
        bench.watched(10)
        bench.answer = (True, WaitCause.NEXT_TRY)
        bench.watched(50)
    assert bench.locks == 1


def test_a_lost_base_counts_without_base_nor_terminal(bench: Bench) -> None:
    """Une lecture réussie avant la coupure ne sert plus : seul le temps compte."""
    assert bench.look()
    for _ in range(15 * 6 + 1):
        bench.exits.begin()
        bench.exits.base_lost(account_proven=True)
        bench.exits.watch(decided=False)
        bench.later(10)
    assert bench.locks == 1
    assert bench.reads == 1


@pytest.mark.parametrize("left", ["rien", "position", "ordre", "issue"])
def test_a_long_outage_spares_only_a_proven_empty_account(bench: Bench, left: str) -> None:
    bench.held = (OURS,) if left == "position" else ()
    bench.orders = (order(5, done=False),) if left == "ordre" else ()
    assert bench.look()
    bench.exits.whole_pass(succeeded=True, settled=left != "issue")
    for _ in range(16 * 6):
        bench.exits.base_lost(account_proven=True)
        bench.later(10)
    assert bench.locks == (0 if left == "rien" else 1)
