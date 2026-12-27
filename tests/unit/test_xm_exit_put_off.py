"""La base refuse d'écrire : chaque fermeture qui attend est nommée, et **rien d'autre ne change** (ADR 0058, § 8).

Suite de ``test_xm_exit_write_refused``, sur le même banc. Résultat ``SIMULATED``, qui ne mesure rien.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal

import pytest
from structlog.testing import capture_logs

from tests.control_path_support import MAGIC
from tests.control_service_support import A
from tests.factories import NOW, mandate
from tests.fake_broker_support import GOLD
from tests.unit.test_exit_alerts import FIRST, Watch, told
from tests.unit.test_runtime_xm_exits import entry_of
from tests.unit.test_xm_exit_write_refused import A_MINUTE, RefusingBook, book, everything, nothing, world
from tests.unit.test_xm_recovery_fake_broker import ENOUGH, PASS, Program, Terminal, World
from traderia.control.exit_book import ExitDone, ExitOpened
from traderia.control_service.base_outage import LIMIT
from traderia.control_service.exit_alerts import DueSince, WaitCause
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.xm_loop import XmState
from traderia.core.contracts import HoldingRules
from traderia.core.contracts.enums import ManagementReason, Side
from traderia.core.ids import order_comment, uuid7
from traderia.core.ports import BrokerPosition

pytestmark = pytest.mark.unit
__all__ = ["book", "world"]  # les deux montages du premier fichier

ASIDE: DueSince = (8, NOW)
MISSING = ManagementReason.MISSING_STOP


def lines(logs: Iterable[Mapping[str, object]], name: str) -> set[tuple[object, object]]:
    """Ticket et heure : la clé par laquelle le lecteur d'alertes ouvre, puis ferme, un incident."""
    return {(log["position_ticket"], log["due_since"]) for log in logs if log["event"] == f"exit_alert.{name}"}


def protected_position(world: World, *, magic: int) -> int:
    """Une position qui a son stop. Avec le numéro du programme, une entrée de la base l'explique."""
    ticket = world.broker.inject_position(
        GOLD, Side.BUY, Decimal("0.01"), stop_loss=Decimal("1990.00"), magic=magic, comment=order_comment(uuid7())
    )
    if magic == MAGIC:
        [held] = [one for one in world.broker.positions() if one.ticket == ticket]
        world.entries.append(entry_of(held))
    return ticket


def tickets_of(found: set[tuple[object, object]]) -> set[object]:
    return {ticket for ticket, _ in found}


@pytest.mark.parametrize("unreadable", [False, True], ids=["carnet-relu", "carnet-non-relu"])
def test_every_close_behind_a_refused_write_is_named_until_its_position_is_gone(
    world: World, book: RefusingBook, unreadable: bool
) -> None:
    """La première décision n'a pas pu s'écrire. La seconde attend derrière elle : elle aussi a une position ouverte."""
    tickets, program = {world.hold(), world.hold()}, Program(world)
    book.refuses, book.unreadable = everything, unreadable
    with capture_logs() as logs:
        assert program.until(lambda: bool(book.refused))
        assert program.run(A_MINUTE)
        assert tickets_of(lines(logs, "overdue")) == tickets and world.requests == []
        book.refuses = nothing
        assert program.run(1)
        assert lines(logs, "cleared") == set() and bool(world.requests) is not unreadable
        book.unreadable = False
        assert program.run(ENOUGH)
    assert world.closes() == dict.fromkeys(tickets, 1) and world.held() == frozenset()
    assert sorted(book.opened()) == sorted(tickets) and program.state is XmState.OPEN
    assert lines(logs, "cleared") == lines(logs, "overdue") and len(lines(logs, "cleared")) == len(tickets)


def test_a_close_behind_a_refused_end_is_named_and_the_long_cut_rule_counts_it(
    world: World, book: RefusingBook
) -> None:
    """L'écriture refusée est la fin d'une autre fermeture : c'est quand même la base qui retient celle-ci."""
    first, program = world.hold(), Program(world)
    assert program.until(lambda: world.closes() == {first: 1})
    book.refuses = everything
    assert program.until(lambda: any(isinstance(event, ExitDone) for event in book.refused))
    second = world.hold()
    with capture_logs() as logs:
        assert program.run(A_MINUTE + int(LIMIT.total_seconds()) // PASS)
    assert second in tickets_of(lines(logs, "overdue")) and world.closes() == {first: 1}
    assert {log["cause"] for log in logs if log["event"] == "exit_alert.overdue"} == {"BASE_DOWN"}
    assert "base_outage.limit_reached" in {log["event"] for log in logs}
    book.refuses = nothing
    assert program.run(ENOUGH)
    assert world.closes() == {first: 1, second: 1} and world.held() == frozenset()
    assert program.state is XmState.OPEN


@pytest.mark.parametrize("foreign", [False, True], ids=["seules", "avec-une-position-ouverte-a-la-main"])
def test_a_close_whose_reason_is_gone_is_neither_written_nor_sent(
    world: World, book: RefusingBook, monkeypatch: pytest.MonkeyPatch, foreign: bool
) -> None:
    """Pendant le refus, la seconde position reçoit un stop : elle n'est plus à fermer. Nommée jusqu'au retour de la
    base, elle ne laisse aucune trace au carnet. Une position ouverte à la main n'y change rien."""
    by_hand = {protected_position(world, magic=0)} if foreign else set()
    tickets, program = {world.hold(), world.hold()}, Program(world)
    book.refuses = everything
    assert program.until(lambda: bool(book.refused))
    first = book.refused[0].position_ticket
    [second] = tickets - {first}
    read = Terminal.positions

    def protected(
        terminal: Terminal, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        return tuple(
            replace(one, stop_loss=one.open_price - Decimal(5)) if one.ticket == second else one
            for one in read(terminal, symbol=symbol, magic=magic, comment=comment)
        )

    with capture_logs() as logs:
        assert program.run(A_MINUTE)
        monkeypatch.setattr(Terminal, "positions", protected)
        assert program.run(5)
        book.refuses = nothing
        assert program.run(ENOUGH)
    ended = {log["position_ticket"]: log["outcome"] for log in logs if log["event"] == "exit_alert.cleared"}
    assert ended == {first: "POSITION_GONE", second: "NOT_DECIDED_AGAIN"}
    assert book.opened() == [first] and world.closes() == {first: 1}
    assert world.held() == {second} | by_hand


def no_mandate(world: World, patch: pytest.MonkeyPatch) -> None:
    patch.setattr(world.path.settings, "mandate", None)


def no_opening_hour(_world: World, patch: pytest.MonkeyPatch) -> None:
    patch.setattr("tests.unit.test_xm_recovery_fake_broker.START", None)


@pytest.mark.parametrize("hide", [no_mandate, no_opening_hour], ids=["mandat-illisible", "heure-refusee"])
def test_a_mandate_that_cannot_judge_now_and_then_never_restarts_the_wait(
    world: World, book: RefusingBook, monkeypatch: pytest.MonkeyPatch, hide: Callable[[World, pytest.MonkeyPatch], None]
) -> None:
    """Seul le mandat demande la seconde fermeture. Un passage sur dix, il ne peut rien juger : aucune règle ne la
    demande, et elle attend toujours."""
    first, program = world.hold(), Program(world)
    assert program.until(lambda: world.closes() == {first: 1})
    book.refuses = everything
    assert program.until(lambda: any(isinstance(event, ExitDone) for event in book.refused))
    monkeypatch.setattr(world.path.settings, "mandate", mandate(holding=HoldingRules(max_holding_days=0)))
    second = protected_position(world, magic=MAGIC)
    with capture_logs() as logs:
        for number in range(2 * A_MINUTE):
            with monkeypatch.context() as this_pass:
                if number % 10 == 0:
                    hide(world, this_pass)
                assert program.run(1)
    named = [ticket for ticket, _ in lines(logs, "overdue")]
    assert named.count(second) == 1 and second not in tickets_of(lines(logs, "cleared"))
    assert world.closes() == {first: 1} and second in world.held()


@pytest.mark.parametrize("hide", [no_mandate, no_opening_hour], ids=["mandat-illisible", "heure-refusee"])
def test_once_the_base_accepts_again_a_close_nobody_can_judge_waits_without_blaming_it(
    world: World, book: RefusingBook, monkeypatch: pytest.MonkeyPatch, hide: Callable[[World, pytest.MonkeyPatch], None]
) -> None:
    """La base a tout écrit. Le mandat, seul à demander la seconde fermeture, ne peut plus juger pendant 15 minutes :
    elle attend encore et se redit, la base n'y est pour rien, et la règle des longues coupures se tait."""
    first, program = world.hold(), Program(world)
    assert program.until(lambda: world.closes() == {first: 1})
    book.refuses = everything
    assert program.until(lambda: any(isinstance(event, ExitDone) for event in book.refused))
    monkeypatch.setattr(world.path.settings, "mandate", mandate(holding=HoldingRules(max_holding_days=0)))
    second = protected_position(world, magic=MAGIC)
    assert program.run(5)
    book.refuses = nothing
    with monkeypatch.context() as meanwhile, capture_logs() as logs:
        hide(world, meanwhile)
        assert program.run(A_MINUTE + int(LIMIT.total_seconds()) // PASS)
    waiting = [log for log in logs if log["event"] == "exit_alert.overdue"]
    assert len(waiting) > 1 and {(log["position_ticket"], log["cause"]) for log in waiting} == {(second, "OTHER")}
    assert "base_outage.limit_reached" not in {log["event"] for log in logs}
    assert program.run(ENOUGH)
    assert world.closes() == {first: 1, second: 1} and world.held() == frozenset()


# --- l'alerte seule


def test_a_decision_put_off_is_named_once_and_waits_for_the_base_only_while_it_refuses() -> None:
    watch = Watch()
    with capture_logs() as logs:
        for _ in range(2):
            watch.alerts.look([FIRST], put_off=[ASIDE, (FIRST[0], NOW + timedelta(seconds=1))])
            watch.wait(60)
        watch.alerts.look([FIRST], put_off=[ASIDE])
    assert [(log["position_ticket"], log["cause"]) for log in told(logs, "overdue")] == [(7, "OTHER"), (8, "OTHER")]
    assert watch.alerts.why_waiting == {FIRST: WaitCause.OTHER, ASIDE: WaitCause.OTHER}
    watch.unconfirmed = [ExitOpened(account_ref=A, position_ticket=9, reason=MISSING, at=NOW)]
    assert watch.alerts.why_waiting == {FIRST: WaitCause.OTHER, ASIDE: WaitCause.BASE_DOWN}


@pytest.mark.parametrize("aside_first", [True, False], ids=["partie-avant-l-examen", "partie-apres"])
def test_once_written_it_stays_the_same_alert(aside_first: bool) -> None:
    """Écrite, elle porte une heure neuve : l'alerte garde la première, sans se redire, et finit sous la même clé."""
    watch, written = Watch(), (ASIDE[0], NOW + timedelta(seconds=90))
    with capture_logs() as logs:
        for _ in range(2):
            watch.alerts.look([], put_off=[ASIDE])
            watch.wait(60)
        if not aside_first:
            watch.alerts.look([written])
        watch.alerts.left(written)
        watch.alerts.look([written])
        assert watch.alerts.why_waiting == {written: WaitCause.PREVIOUS_UNSETTLED}
        watch.wait(10)
        watch.alerts.look([])
    spoken = [log for log in logs if log["event"] != "exit_alert.watching"]
    assert [log["event"] for log in spoken] == ["exit_alert.overdue", "exit_alert.sent", "exit_alert.cleared"]
    assert {log["due_since"] for log in spoken} == {NOW.isoformat()}
    assert [log["waited_seconds"] for log in spoken] == [60, 120, 130]


@pytest.mark.parametrize(("waited", "outcomes"), [(59, []), (60, ["NOT_DECIDED_AGAIN"])])
@pytest.mark.parametrize("due", [[], None], ids=["carnet-relu", "carnet-non-relu"])
def test_a_decision_no_longer_put_off_never_claims_that_its_position_is_gone(
    due: list[DueSince] | None, waited: int, outcomes: list[str]
) -> None:
    watch = Watch()
    with capture_logs() as logs:
        watch.alerts.look(due, put_off=[ASIDE])
        watch.wait(waited)
        watch.alerts.look(due)
        watch.wait(600)
        watch.alerts.look(due)
    assert [log["outcome"] for log in told(logs, "cleared")] == outcomes and told(logs, "overdue") == []


# --- la reprise seule


def test_a_refused_decision_keeps_its_first_hour_and_adds_nothing_to_write(world: World, book: RefusingBook) -> None:
    recovery = ExitRecovery(book, world.clock, accounts=frozenset({A}))
    assert recovery.rebuild()
    book.refuses = everything
    began = world.clock.now()
    for _ in range(3):
        for ticket in (1, 2):
            recovery.exit_decided(A, ticket, MISSING)
        world.clock.advance(PASS)
    assert dict(recovery.put_off(A)) == {1: began, 2: began} and recovery.put_off("un-autre-compte") == ()
    assert [event.position_ticket for event in recovery.unconfirmed(A)] == [1] and book.opened() == []
    book.refuses = nothing
    recovery.exit_decided(A, 2, MISSING)
    assert recovery.put_off(A) == () and book.opened() == [1, 2]  # la première a été reprise avant elle
    assert recovery.book is not None and recovery.book.due_since(A, 2) == world.clock.now()


def test_when_every_rule_is_done_nothing_stays_put_off(world: World, book: RefusingBook) -> None:
    recovery = ExitRecovery(book, world.clock, accounts=frozenset({A, "un-autre-compte"}))
    book.refuses = everything
    for account in (A, "un-autre-compte"):
        recovery.exit_decided(account, 1, MISSING)
    recovery.all_decided(A)
    assert recovery.put_off(A) == () and dict(recovery.put_off("un-autre-compte")).keys() == {1}


def test_a_book_says_which_account_it_keeps(world: World) -> None:
    recovery = ExitRecovery(world.book, world.clock, accounts=frozenset({A}))
    assert recovery.keeps(A) and not recovery.keeps("un-autre-compte")
