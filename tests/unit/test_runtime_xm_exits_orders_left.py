"""Un ordre d'ouverture dont l'annulation n'est pas finie retient la fin d'un arrêt, et le compte n'est pas cru vide."""

from __future__ import annotations

import pytest

from tests.unit.test_mt5_reconcile import order
from tests.unit.test_runtime_xm_exits import Bench
from tests.unit.test_runtime_xm_steps import Case
from traderia.control_service.loop import DueExit

pytestmark = pytest.mark.unit


def gone(bench: Bench, ticket: int) -> DueExit:
    return DueExit(position_ticket=None, order_ticket=ticket, due_since=bench.clock.now())


def empty_pass(bench: Bench) -> bool:
    """Un passage réussi, sans aucune position : le compte est-il cru vide ?"""
    bench.held = ()
    assert bench.look()
    bench.exits.whole_pass(succeeded=True, settled=True)
    return bench.exits._parts.outage.account_empty


def test_an_account_without_anything_is_believed_empty() -> None:
    bench = Bench()
    assert empty_pass(bench) and bench.exits.orders_left() == ()


def test_an_order_gone_without_a_known_fate_is_still_left() -> None:
    bench = Bench()
    seen = bench.orders = (order(31),)
    bench.cancels.waiting = (gone(bench, 31), gone(bench, 32))
    assert not empty_pass(bench)
    assert bench.exits.orders_left() == (seen[0].ticket, 32)
    bench.orders = ()
    assert not empty_pass(bench) and bench.exits.orders_left() == (31, 32)
    bench.cancels.waiting = ()
    assert empty_pass(bench) and bench.exits.orders_left() == ()


def test_the_end_of_a_stop_waits_for_it() -> None:
    case = Case()
    case.bench.held = ()
    assert case.steps.read_positions()
    left = case.steps.left()
    assert left is not None and left.resting_orders == ()
    case.bench.cancels.waiting = (gone(case.bench, 31),)
    left = case.steps.left()
    assert left is not None and left.resting_orders == (31,)
