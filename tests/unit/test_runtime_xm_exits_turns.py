"""``XmExits`` et les tours de la réserve : l'ordre complet des sorties dues, la réponse qu'une fermeture en échec garde
jusqu'au passage suivant, et ce que la lecture du passage apprend au carnet quand une sortie qui attend ne relit plus
rien (ADR 0024, amendement 2)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from tests.unit.test_mt5_reconcile import order, position
from tests.unit.test_runtime_xm_exits import BARE, OURS, A, Bench, entry_of
from traderia.control.exits import IssuedExit
from traderia.control.position_identity import numbers_of
from traderia.control_service.exit_alerts import WaitCause
from traderia.control_service.loop import DueExit
from traderia.control_service.xm_loop import ExitAct
from traderia.core.contracts.enums import ManagementReason
from traderia.core.ids import uuid7

pytestmark = pytest.mark.unit


def test_a_position_born_from_an_order_seen_by_the_pass_is_never_taken_for_the_closed_one() -> None:
    bench = Bench()
    bench.owe()
    waiting = order(5, done=False)
    bench.orders = (waiting,)
    bench.look()
    later = replace(OURS, ticket=waiting.ticket, identifier=waiting.ticket)
    book = bench.recovery.book
    assert book is not None
    assert book.doubtful(A, BARE.ticket, (numbers_of(later),)) == frozenset()
    stranger = replace(OURS, ticket=waiting.ticket + 1, identifier=waiting.ticket + 1)
    assert book.doubtful(A, BARE.ticket, (numbers_of(stranger),)) == {numbers_of(stranger)}


def test_the_loop_forgets_the_turn_of_a_close_that_ended() -> None:
    """Finie puis rouverte, une fermeture est neuve : elle ne passe pas derrière les autres pour un tour d'avant."""
    bench = Bench()
    again = bench.owe()
    never_served = replace(again, position_ticket=OURS.ticket)
    turns = bench.exits._parts.turns
    assert turns.take(BARE.ticket)
    bench.exits.watch(decided=True)
    assert turns.order((again, never_served)) == (never_served, again)  # encore due : son tour reste compté
    bench.held = ()
    for _ in range(2):  # la fin se constate en deux lectures
        bench.later(10)
        bench.look()
    assert bench.due() == ()
    bench.exits.watch(decided=True)
    assert turns.order((again, never_served)) == (again, never_served)


# --- l'ordre complet --------------------------------------------------------------------------------------------------

BARE_TICKETS = {0: 31, 1: 32, 3: 33}  # par nombre d'essais déjà commencés : sans stop
KEPT_TICKETS = {0: 41, 1: 42, 3: 43}  # les mêmes, avec leur stop
ORDER = 51


def several(bench: Bench) -> None:
    """Six fermetures dues et une annulation, inscrites dans l'ordre le plus défavorable."""
    kept = [position(ticket) for ticket in reversed(KEPT_TICKETS.values())]
    bare = [replace(position(ticket), stop_loss=None) for ticket in reversed(BARE_TICKETS.values())]
    bench.held = (*kept, *bare)
    bench.entries = [entry_of(one) for one in bench.held]
    assert bench.look()
    book, turns = bench.recovery.book, bench.exits._parts.turns
    assert book is not None
    for one in kept:
        book.decide(A, one.ticket, ManagementReason.HOLDING_RULE, now=bench.clock.now(), identifier=one.identifier)
    assert bench.look()  # deuxième lecture : les trois sans stop sont dues, après les autres
    for tickets in (KEPT_TICKETS, BARE_TICKETS):
        for tries, ticket in tickets.items():
            for _ in range(tries):
                bench.exits.begin()
                assert turns.take(ticket)
    cancel = DueExit(position_ticket=None, order_ticket=ORDER, due_since=bench.clock.now())
    bench.cancels.waiting = (cancel,)
    assert bench.look()


def test_the_whole_order_of_the_exits_of_a_pass() -> None:
    """Les positions sans stop, puis les fermetures déjà essayées deux fois, dans l'ordre de leur attente, puis les
    premiers essais des autres, puis les annulations, puis leurs deuxièmes essais. Une annulation ne passe donc jamais
    avant une position sans stop, même déjà refusée plusieurs fois."""
    bench = Bench()
    several(bench)
    assert [due.position_ticket or due.order_ticket for due in bench.due()] == [
        *(BARE_TICKETS[0], BARE_TICKETS[1]),
        *(KEPT_TICKETS[3], BARE_TICKETS[3]),  # la première a eu son dernier tour avant la seconde
        KEPT_TICKETS[0],
        ORDER,
        KEPT_TICKETS[1],
    ]


def test_each_close_tried_often_has_its_turn_whether_it_has_a_stop_or_not() -> None:
    """Une seule part par passage. Un rang à part pour celle qui n'a pas de stop lui donnerait chaque passage."""
    bench = Bench()
    several(bench)
    often, turns = {BARE_TICKETS[3], KEPT_TICKETS[3]}, bench.exits._parts.turns
    served = []
    for _ in range(4):
        bench.exits.begin()
        assert bench.look()
        first = next(due.position_ticket for due in bench.due() if due.position_ticket in often)
        assert first is not None and turns.take(first)
        served.append(first)
    assert served == [KEPT_TICKETS[3], BARE_TICKETS[3]] * 2


def test_after_a_restart_the_one_without_a_stop_goes_first() -> None:
    """Personne n'a encore eu son tour ; les fermetures signées avant l'arrêt comptent comme des essais."""
    bench = Bench()
    several(bench)
    bench.exits._parts.turns.keep(())
    book, kept, bare = bench.recovery.book, KEPT_TICKETS[0], BARE_TICKETS[0]
    assert book is not None
    for ticket in (kept, bare):
        for _ in range(2):
            issued = IssuedExit(command_id=uuid7(), expires_at=bench.clock.now())
            book.issued(A, ticket, issued, now=bench.clock.now())
    found = [due.position_ticket for due in bench.due()]
    assert found.index(kept) == found.index(bare) + 1


def test_a_stop_lost_since_changes_the_place_of_a_close_already_refused() -> None:
    """La lecture de **ce** passage décide : la position que son stop protégeait encore passe devant."""
    bench = Bench()
    several(bench)
    lost = KEPT_TICKETS[1]
    bench.held = tuple(replace(one, stop_loss=None) if one.ticket == lost else one for one in bench.held)
    assert bench.look()
    found = [due.position_ticket or due.order_ticket for due in bench.due()]
    assert found.index(lost) < found.index(KEPT_TICKETS[0]) < found.index(ORDER)


def test_without_the_reading_of_the_pass_every_close_goes_before_a_cancellation() -> None:
    """Personne ne sait alors si une position a encore son stop."""
    bench = Bench()
    several(bench)
    bench.exits.begin()
    found = [due.position_ticket or due.order_ticket for due in bench.due()]
    assert found[-1] == ORDER and len(found) == len(BARE_TICKETS) + len(KEPT_TICKETS) + 1


def test_a_position_without_a_stop_is_known_by_its_identifier() -> None:
    """Son ancien ticket est porté par une autre, qui a son stop : elle reste sans stop."""
    bench = Bench()
    several(bench)
    bare = BARE_TICKETS[1]
    moved = replace(next(one for one in bench.held if one.ticket == bare), ticket=bare + 100)
    other = replace(position(bare), identifier=bare + 200)
    bench.entries.append(entry_of(other))
    bench.held = (*(one for one in bench.held if one.ticket != bare), moved, other)
    assert bench.look()
    found = [due.position_ticket for due in bench.due()]
    assert found.index(bare) < found.index(KEPT_TICKETS[0])


# --- une réponse vaut jusqu'au passage suivant ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cause", "act", "tries"),
    [
        pytest.param(WaitCause.OTHER, ExitAct.BLOCKED, 1, id="illisible"),
        pytest.param(WaitCause.NO_PRICE, ExitAct.WAITS, 1, id="sans-prix"),
        pytest.param(WaitCause.QUOTA_BUSY, ExitAct.WAITS, 1, id="quota-plein"),
        pytest.param(WaitCause.POSITION_DOUBT, ExitAct.WAITS, 2, id="peut-etre-une-autre"),
        pytest.param(WaitCause.BASE_SLOW, ExitAct.BLOCKED, 2, id="base-lente"),
        pytest.param(WaitCause.BASE_DOWN, ExitAct.BLOCKED, 2, id="base-coupee"),
    ],
)
def test_a_close_that_failed_is_not_read_twice_in_a_pass(cause: WaitCause, act: ExitAct, tries: int) -> None:
    bench = Bench()
    due = bench.owe()
    turns = bench.exits._parts.turns
    assert turns.take(BARE.ticket)
    bench.answer = (False, cause)
    assert [bench.exits.act(due), bench.exits.act(due)] == [act, act] and bench.tries == tries
    bench.exits.begin()
    assert turns.take(BARE.ticket)
    bench.answer = (True, None)
    assert bench.exits.act(due) is ExitAct.TRIED and bench.tries == tries + 1


def test_a_close_that_never_started_is_asked_again_in_the_same_pass() -> None:
    """Rien ne s'est lu pour elle : une étape a pu libérer sa place."""
    bench = Bench()
    due = bench.owe()
    bench.answer = (False, WaitCause.QUOTA_BUSY)
    assert bench.exits.act(due) is ExitAct.WAITS and bench.exits.act(due) is ExitAct.WAITS
    assert bench.tries == 2
