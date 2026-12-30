"""La boucle d'un compte XM quand le carnet des sorties n'est pas relu : les annulations partent, et rien d'autre.

Même banc que ``test_xm_loop`` : étapes factices, horloges avancées à la main.
"""

from __future__ import annotations

import pytest

from tests.factories import NOW
from tests.unit.test_xm_loop import Bench
from traderia.control_service.loop import DueExit
from traderia.control_service.xm_loop import ExitAct, OrdersOnly, XmState

pytestmark = pytest.mark.unit

CLOSE = DueExit(position_ticket=7, order_ticket=None, due_since=NOW)
CANCEL = DueExit(position_ticket=None, order_ticket=5, due_since=NOW)


@pytest.fixture
def orders() -> list[DueExit]:
    """Les annulations dues : elles ne viennent pas du carnet."""
    return [CANCEL]


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch, orders: list[DueExit]) -> Bench:
    built = Bench()
    steps = built.steps
    steps.due, steps.book_read = [CLOSE], False

    def due_exits() -> tuple[DueExit, ...] | OrdersOnly:
        return (*steps.due, *orders) if steps.book_read else OrdersOnly(orders=tuple(orders))

    monkeypatch.setattr(steps, "due_exits", due_exits)
    return built


def test_the_cancellation_leaves_once_a_pass_and_the_exits_are_not_examined(bench: Bench) -> None:
    for _ in range(3):
        view = bench.run()
        assert bench.exits() == [5]
        assert not view.exits_examined and not view.exits_once_examined
        assert view.state not in (XmState.OPEN, XmState.ENTRIES_LOCKED)


def test_no_intent_is_taken_even_with_no_doubt_and_no_order_left(bench: Bench, orders: list[DueExit]) -> None:
    bench.steps.intents = 1
    orders.clear()
    for _ in range(3):
        assert bench.run().state is not XmState.OPEN and "take_intent" not in bench.calls


def test_a_closed_gateway_still_holds_the_cancellation(bench: Bench) -> None:
    bench.steps.does["rebuild"] = lambda: False
    bench.run()
    assert bench.exits() == []


@pytest.mark.parametrize("act", [ExitAct.WAITS, ExitAct.BLOCKED])
def test_a_cancellation_that_does_not_leave_is_tried_again(bench: Bench, act: ExitAct) -> None:
    bench.steps.acts[5] = act
    for _ in range(2):
        bench.run()
        assert bench.exits() and set(bench.exits()) == {5}


def test_once_the_book_is_read_both_leave_and_the_exits_are_examined(bench: Bench) -> None:
    bench.run()
    bench.steps.book_read = True
    view = bench.run()
    assert bench.exits() == [7, 5] and view.exits_examined
