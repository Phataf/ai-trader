"""Une transaction en retard ne fait jamais conclure « rien exécuté », ni « partiel, définitif ».

L'ordre dit ce qu'il a exécuté : volume demandé moins volume restant. Les transactions et la position disent ce qu'on en
voit. Tant que les deux ne s'accordent pas, l'historique est incomplet : la commande reste ``UNKNOWN``, les entrées
attendent, les sorties partent. Historique figé, tout est ``SIMULATED``. Que XM tienne ce volume restant de la même
façon est l'hypothèse H-XM-ORDER-REMAINDER (``docs/runbook/xm-facts.md``).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal

import pytest

from tests.dispatch_support import Command, World, closing, entry, partial_closing
from tests.unit.test_mt5_partial_remainder import EXECUTING, dispatcher, unknown
from tests.unit.test_mt5_reconcile import VOLUME, History, deal, order, position, query
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import BrokerDeal, BrokerOrder, OrderState
from traderia.mt5.reconcile import ReconcileResult, ReconcileStatus, reconcile

pytestmark = pytest.mark.unit

S = CommandStatus
HALF = VOLUME / 2
NOTHING = Decimal(0)
ENDED = [OrderState.CANCELED, OrderState.EXPIRED, OrderState.REJECTED]


def ended(state: OrderState, *, remaining: Decimal) -> BrokerOrder:
    return replace(order(state=state), volume_current=remaining)


def resting(state: OrderState, *, remaining: Decimal) -> BrokerOrder:
    return replace(order(state=state, done=False), volume_current=remaining)


def read(*, done: tuple[BrokerOrder, ...] = (), deals: tuple[BrokerDeal, ...] = (), **over: object) -> ReconcileResult:
    return reconcile(History(done=done, deals=deals, **over), query())  # type: ignore[arg-type]


def lagging(result: ReconcileResult, reason: str) -> bool:
    return (result.status, result.final, result.reasons) == (ReconcileStatus.INCOMPLETE, False, (reason,))


# ------------------------------------------------------------------------------------------ exécution partielle


@pytest.mark.parametrize("make", EXECUTING)
@pytest.mark.parametrize("state", ENDED)
def test_a_late_deal_never_reads_as_nothing_executed(state: OrderState, make: Callable[[], Command]) -> None:
    """Réponse perdue, moitié exécutée, reste annulé, et la transaction tarde. Puis elle arrive."""
    world, gateway, book, audit, command_id = unknown(make)
    remainder = ended(state, remaining=HALF)
    early = read(done=(remainder,))
    assert lagging(early, "DEALS_DISAGREE_WITH_ORDER")
    assert gateway.settle(world.command, early) is S.UNKNOWN
    assert not book.record(command_id, early)
    assert book.blocking and audit.events[-1][1] == "order.reconciliation.open"

    late = read(done=(remainder,), deals=(deal(volume=HALF),))
    assert (late.status, late.final, late.filled_volume) == (ReconcileStatus.PARTIALLY_FILLED, True, HALF)
    assert gateway.settle(world.command, late) is S.PARTIALLY_FILLED
    assert book.record(command_id, late)
    assert not book.blocking and world.sends == 1


def test_a_deal_that_never_comes_holds_the_entries_and_no_exit() -> None:
    """Aucun nombre de lectures ne tranche : l'entrée reste inconnue, les entrées attendent, les sorties partent."""
    world, gateway, book, _, command_id = unknown(entry)
    for _ in range(20):
        found = read(done=(ended(OrderState.CANCELED, remaining=HALF),))
        assert gateway.settle(world.command, found) is S.UNKNOWN
        assert not book.record(command_id, found)
    next_entry = World(entry())
    assert dispatcher(next_entry, book).dispatch(next_entry.command) is S.CANCELLED
    assert next_entry.sends == 0
    for make in (closing, partial_closing):
        leaving = World(make())
        assert dispatcher(leaving, book).dispatch(leaving.command) in {S.FILLED, S.PARTIALLY_FILLED}
        assert leaving.sends == 1
    assert world.sends == 1


@pytest.mark.parametrize(
    ("whole", "remaining", "state"),
    [(VOLUME, NOTHING, OrderState.FILLED), (VOLUME * 2, HALF, OrderState.CANCELED)],
    ids=["filled", "cancelled-remainder"],
)
def test_one_deal_of_several_is_not_a_final_partial(whole: Decimal, remaining: Decimal, state: OrderState) -> None:
    """Deux transactions attendues, une seule visible : le volume exécuté serait sous-estimé pour toujours."""
    placed = replace(order(state=state, volume=whole), volume_current=remaining)
    asked = query(volume=whole)
    assert lagging(reconcile(History(done=(placed,), deals=(deal(volume=HALF),)), asked), "DEALS_DISAGREE_WITH_ORDER")
    rest = whole - remaining - HALF
    both = reconcile(History(done=(placed,), deals=(deal(volume=HALF), deal(71, volume=rest))), asked)
    assert both.final and both.filled_volume == whole - remaining


# ------------------------------------------------------------------------------------------------ rien d'exécuté


@pytest.mark.parametrize("make", EXECUTING)
@pytest.mark.parametrize("state", ENDED)
def test_nothing_executed_stays_a_final_answer(state: OrderState, make: Callable[[], Command]) -> None:
    world, gateway, book, _, command_id = unknown(make)
    found = read(done=(ended(state, remaining=VOLUME),))
    assert (found.status, found.final, found.reasons) == (ReconcileStatus.NOT_EXECUTED, True, ())
    assert gateway.settle(world.command, found) is S.FAILED
    assert book.record(command_id, found)


# ------------------------------------------------------------------------- l'ordre dit « rien », une trace dit « si »


@pytest.mark.parametrize("volume", [HALF, VOLUME])
@pytest.mark.parametrize("state", [*ENDED, OrderState.FILLED])
def test_a_deal_against_an_untouched_order_is_never_final(state: OrderState, volume: Decimal) -> None:
    found = read(done=(ended(state, remaining=VOLUME),), deals=(deal(volume=volume),))
    assert lagging(found, "DEALS_DISAGREE_WITH_ORDER")


@pytest.mark.parametrize("state", ENDED)
def test_a_position_against_an_untouched_order_is_never_final(state: OrderState) -> None:
    found = read(done=(ended(state, remaining=VOLUME),), pos=(position(),))
    assert lagging(found, "POSITION_WITHOUT_DEALS")


# ------------------------------------------------------------------------------------------- ordre encore ouvert


def test_a_resting_order_partly_executed_does_not_leave_the_register() -> None:
    """``PENDING`` règle la commande. Il ne vaut que si rien n'est exécuté ; sinon le reliquat ouvert bloque."""
    world, gateway, book, _, command_id = unknown(entry)
    found = read(pending=(resting(OrderState.PARTIAL, remaining=HALF),))
    assert lagging(found, "DEALS_DISAGREE_WITH_ORDER")
    assert gateway.settle(world.command, found) is S.UNKNOWN
    assert not book.record(command_id, found)
    open_rest = read(pending=(resting(OrderState.PARTIAL, remaining=HALF),), deals=(deal(volume=HALF),))
    assert (open_rest.status, open_rest.final) == (ReconcileStatus.PARTIALLY_FILLED, False)


def test_a_resting_order_with_a_position_is_not_simply_pending() -> None:
    found = read(pending=(resting(OrderState.PLACED, remaining=VOLUME),), pos=(position(),))
    assert lagging(found, "POSITION_WITHOUT_DEALS")


def test_an_untouched_resting_order_is_pending() -> None:
    found = read(pending=(resting(OrderState.PLACED, remaining=VOLUME),))
    assert (found.status, found.final) == (ReconcileStatus.PENDING, False)
