"""La base répond, et refuse d'inscrire une fermeture au carnet : elle ne part pas, puis revient seule (ADR 0058, § 8).

Le banc est celui de ``test_xm_recovery_fake_broker`` : la boucle entière, ses règles, le carnet, l'émetteur signé et le
courtier factice. Seul le carnet en base change ici : il refuse, sans rien écrire, ce que l'essai lui dit de refuser.
``writes_refused`` va plus loin : la base entière répond et refuse d'écrire, donc le bail, les commandes signées, leurs
états, et le quota réservé avant chaque appel à XM. Résultat ``SIMULATED``, qui ne mesure rien.

**Pas prouvé ici** : ce que PostgreSQL répond vraiment dans ces cas.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path as FsPath

import pytest
from sqlalchemy.exc import InternalError, ProgrammingError
from structlog.testing import capture_logs

from tests.control_service_support import A
from tests.unit.test_runtime_xm_failures import LOCK_WAITED, STATEMENT_CUT, AnswerError, caused
from tests.unit.test_xm_recovery_fake_broker import (
    ENOUGH,
    PASS,
    BookInBase,
    CommandsInBase,
    Lease,
    Program,
    SignedInBase,
    Terminal,
    World,
    closed_once,
    restarted,
)
from traderia.control import exit_issuance
from traderia.control.exit_book import CommandIssued, ExitDone, ExitEvent, ExitOpened, ExitStoreError
from traderia.control_service.base_outage import LIMIT
from traderia.control_service.exit_alerts import OVERDUE_AFTER_SECONDS, WaitCause
from traderia.control_service.xm_loop import XmState
from traderia.core.ports import TradeRetcode
from traderia.mt5.fake_broker import ForceRetcode
from traderia.storage.db.budget import LeaseError, SharedBudgetUnavailableError
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

READ_ONLY = InternalError("INSERT", {}, AnswerError("25006"))
NO_RIGHT = ProgrammingError("INSERT", {}, AnswerError("42501"))
A_MINUTE = int(OVERDUE_AFTER_SECONDS) // PASS + 5  # passages : la règle des deux lectures, puis 60 secondes


class RefusingBook(BookInBase):
    """Le carnet en base, qui refuse sans rien écrire."""

    def __init__(self, world: World) -> None:
        super().__init__(world)
        self.why: Exception = STATEMENT_CUT
        self.refuses: Callable[[ExitEvent], bool] = nothing
        self.unreadable = False
        self.refused: list[ExitEvent] = []

    def append(self, event: ExitEvent) -> int:
        if self.refuses(event):
            self.refused.append(event)
            raise caused(ExitStoreError("écriture refusée"), self.why)
        return super().append(event)

    def read_after(self, after: int) -> tuple[tuple[int, ExitEvent], ...]:
        if self.unreadable:
            raise caused(ExitStoreError("lecture refusée"), self.why)
        return super().read_after(after)

    def opened(self) -> list[int]:
        return [event.position_ticket for event in self.events() if isinstance(event, ExitOpened)]


def nothing(_event: ExitEvent) -> bool:
    return False


def everything(_event: ExitEvent) -> bool:
    return True


@contextmanager
def writes_refused(
    book: RefusingBook, patch: pytest.MonkeyPatch, why: Exception = READ_ONLY, *, reading: str = "positions"
) -> Iterator[None]:
    """Rien de tout cela ne dit une base perdue : chaque réponse vient d'elle. ``reading`` : le premier appel à XM dont
    le quota est refusé."""

    def refused(kind: Callable[[str], Exception]) -> Callable[..., None]:
        def answer(*_args: object, **_kwargs: object) -> None:
            raise caused(kind("écriture refusée"), why)

        return answer

    with patch.context() as only_here:
        only_here.setattr(Lease, "heartbeat", refused(LeaseError))
        only_here.setattr(CommandsInBase, "move", refused(CommandJournalError))
        only_here.setattr(SignedInBase, "put", refused(CommandJournalError))
        only_here.setattr(Terminal, reading, refused(SharedBudgetUnavailableError))
        book.why, book.refuses = why, everything
        yield
    book.refuses = nothing


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, tmp_path: FsPath) -> World:
    built = World(tmp_path)
    monkeypatch.setattr(exit_issuance, "ContractStore", lambda engine: built.signed)
    built.book = RefusingBook(built)
    return built


@pytest.fixture
def book(world: World) -> RefusingBook:
    assert isinstance(world.book, RefusingBook)
    return world.book


def nothing_left(world: World, program: Program, held: set[int]) -> None:
    """Rien n'est parti, la base n'est pas dite perdue, et aucune entrée n'est permise. Le signe de vie se met « en
    pause » : le gardien peut prendre le relais (§ 10)."""
    assert world.requests == [] and world.held() == held
    assert program.state not in (XmState.BASE_LOST, XmState.OPEN) and world.offered == []
    assert not program.loop.view.exits_examined


@pytest.mark.parametrize("passes", [0, 1, 40])
@pytest.mark.parametrize(
    "why", [STATEMENT_CUT, LOCK_WAITED, READ_ONLY, NO_RIGHT], ids=["lente", "verrou", "lecture-seule", "droit"]
)
def test_a_decision_the_base_refused_leaves_as_soon_as_it_accepts(
    world: World, book: RefusingBook, why: Exception, passes: int
) -> None:
    """Le même événement est réécrit tel quel, et la fermeture part au passage même où il s'écrit."""
    ticket, program = world.hold(), Program(world)
    book.why, book.refuses = why, everything
    assert program.until(lambda: bool(book.refused))
    assert program.run(passes)
    nothing_left(world, program, {ticket})
    assert len({event.event_id for event in book.refused}) == 1 and len(book.refused) > passes
    assert book.opened() == []
    book.refuses = nothing
    assert program.run(1)
    assert world.closes() == {ticket: 1}
    assert program.run(ENOUGH)
    closed_once(world, program, ticket)
    assert book.opened() == [ticket]


def test_two_positions_wait_behind_the_same_refusal_and_both_leave(world: World, book: RefusingBook) -> None:
    """Un événement non écrit retient les décisions suivantes du compte : aucune n'est oubliée."""
    tickets, program = {world.hold(), world.hold()}, Program(world)
    book.refuses = everything
    with capture_logs() as logs:
        assert program.until(lambda: bool(book.refused))
        assert program.run(5)
    nothing_left(world, program, tickets)
    assert {log["position_ticket"] for log in logs if log["event"] == "exit_duty_not_written"} == tickets
    book.refuses = nothing
    assert program.run(ENOUGH)
    assert world.closes() == dict.fromkeys(tickets, 1) and world.held() == frozenset()
    assert sorted(book.opened()) == sorted(tickets) and program.state is XmState.OPEN


def test_a_close_already_in_the_book_never_waits_for_the_refused_one(world: World, book: RefusingBook) -> None:
    """La première est inscrite. La base refuse alors tout : la seconde décision, puis la note de chaque fermeture. Le
    courtier refuse aussi le premier envoi : la première repart quand même, à un passage où rien ne s'écrit."""
    tickets, program = {world.hold(), world.hold()}, Program(world)
    world.broker.script_send(ForceRetcode(TradeRetcode.REJECT))
    book.refuses = lambda _event: bool(book.opened())
    assert program.until(lambda: len(world.requests) == 2)
    [first] = book.opened()
    [second] = tickets - {first}
    assert any(isinstance(event, CommandIssued) for event in book.refused)
    assert program.run(ENOUGH)
    assert world.held() == {second} and world.closes() == {first: 2} and world.offered == []
    book.refuses = nothing
    assert program.run(ENOUGH)
    assert world.closes() == {first: 2, second: 1} and world.held() == frozenset()
    assert program.state is XmState.OPEN


def test_a_base_that_refuses_every_write_holds_both_closes_and_loses_neither(
    world: World, book: RefusingBook, monkeypatch: pytest.MonkeyPatch
) -> None:
    """La première est inscrite, et le courtier vient de la refuser. La seconde n'a pas encore de décision : sans quota,
    les positions ne se lisent plus. Au retour, chacune part, et une seule fois de plus."""
    first, program = world.hold(), Program(world)
    world.broker.script_send(ForceRetcode(TradeRetcode.REJECT))
    assert program.until(lambda: bool(world.requests))
    second = world.hold()
    with writes_refused(book, monkeypatch), capture_logs() as logs:
        assert program.run(A_MINUTE)
    assert world.closes() == {first: 1} and world.held() == {first, second} and world.offered == []
    assert program.state is not XmState.BASE_LOST and not program.loop.view.exits_examined
    told = [log for log in logs if log["log_level"] == "critical"]
    assert {"exit_alert.overdue", "xm_exits.not_decided"} <= {log["event"] for log in told}
    assert program.run(ENOUGH)
    assert world.closes() == {first: 2, second: 1} and world.held() == frozenset()
    assert program.state is XmState.OPEN


def test_an_end_the_base_refused_keeps_the_entries_closed_and_sends_nothing(world: World, book: RefusingBook) -> None:
    ticket, program = world.hold(), Program(world)
    book.refuses = lambda event: isinstance(event, ExitDone)
    assert program.until(lambda: bool(book.refused))
    assert program.run(ENOUGH)
    assert world.closes() == {ticket: 1} and world.held() == frozenset() and world.offered == []
    book.refuses = nothing
    assert program.run(ENOUGH)
    closed_once(world, program, ticket)


def test_a_program_that_dies_before_the_base_accepts_decides_again(world: World, book: RefusingBook) -> None:
    """La décision refusée meurt avec le programme. Sa cause dure encore : le programme neuf la reprend."""
    ticket, program = world.hold(), Program(world)
    book.refuses = everything
    assert program.until(lambda: bool(book.refused))
    assert program.run(3) and book.opened() == []
    book.refuses = nothing
    program = restarted(world)
    assert program.run(ENOUGH)
    closed_once(world, program, ticket)
    assert book.opened() == [ticket]


def test_the_owner_is_told_which_close_waits_and_the_long_cut_rule_counts(world: World, book: RefusingBook) -> None:
    ticket, program = world.hold(), Program(world)
    book.why, book.refuses = READ_ONLY, everything
    with capture_logs() as first:
        assert program.until(lambda: bool(book.refused))
        assert program.run(A_MINUTE)
    told = [log for log in first if log["log_level"] == "critical"]
    assert {"exit_duty_not_written", "xm_exits.not_decided", "exit_alert.overdue"} <= {log["event"] for log in told}
    [overdue] = [log for log in told if log["event"] == "exit_alert.overdue"]
    assert (overdue["account_ref"], overdue["position_ticket"]) == (A, ticket)
    assert overdue["cause"] == WaitCause.BASE_DOWN.value
    assert "base_outage.limit_reached" not in {log["event"] for log in first}
    with capture_logs() as later:
        assert program.run(int(LIMIT.total_seconds()) // PASS)
    assert "base_outage.limit_reached" in {log["event"] for log in later}
    nothing_left(world, program, {ticket})


@pytest.mark.parametrize("why", [LOCK_WAITED, NO_RIGHT], ids=["verrou", "droit"])
def test_a_book_the_base_does_not_let_read_holds_every_close_until_it_does(
    world: World, book: RefusingBook, why: Exception
) -> None:
    """Au démarrage seulement. La décision s'écrit quand même, et la fermeture part au passage où le carnet se lit."""
    ticket, program = world.hold(), Program(world)
    book.why, book.unreadable = why, True
    with capture_logs() as logs:
        assert program.run(A_MINUTE)
    nothing_left(world, program, {ticket})
    assert book.opened() == [ticket]
    assert sum(log["event"] == "exit_journal_unreadable" for log in logs) == A_MINUTE
    assert "xm_exits.not_decided" in {log["event"] for log in logs}
    assert "exit_alert.overdue" not in {log["event"] for log in logs}  # rien ne nomme la fermeture qui attend
    book.unreadable = False
    assert program.run(1)
    assert world.closes() == {ticket: 1}
    assert program.run(ENOUGH)
    closed_once(world, program, ticket)
    assert book.opened() == [ticket]
