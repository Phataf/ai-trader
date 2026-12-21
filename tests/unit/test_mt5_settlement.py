"""Issue inconnue d'un stop déplacé ou d'une annulation (jalon 1.7.2).

Une réconciliation cherche des exécutions ; ces deux commandes n'en produisent pas. On relit donc la position ou
l'ordre. L'état ne dit que ce qui est prouvé. Si la position a disparu, l'entrée cesse de bloquer mais la commande
reste ``UNKNOWN``. Aucun délai ne décide à la place d'une lecture.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal

import pytest

from tests.dispatch_support import Command, World, cancelling, closing, entry, moving_stop
from tests.factories import NOW
from tests.modification_support import no_previous_modification
from tests.mt5_support import AuditTrail
from traderia.control.absence import GoneProof, PositionsSnapshot
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus, ManagementAction, Side
from traderia.core.ids import order_comment, uuid7
from traderia.core.ports import BrokerOrder, BrokerOrderType, BrokerPosition, FillingPolicy, OrderState, TimePolicy
from traderia.mt5.dispatch import Dispatcher, TransitionError
from traderia.mt5.reconcile import OutstandingBook, OutstandingError, OwnerResolution, ReconcileQuery, ReconcileStatus
from traderia.mt5.settlement import Settlement, settle_cancellation, settle_stop_move, settle_stop_move_gone

pytestmark = pytest.mark.unit

S = CommandStatus


def position(stop: str | None, *, side: Side = Side.BUY, ticket: int = 555, symbol: str = "XAUUSD") -> BrokerPosition:
    return BrokerPosition(
        ticket=ticket,
        identifier=ticket,
        symbol=symbol,
        side=side,
        volume=Decimal("0.02"),
        open_price=Decimal("4545.00"),
        current_price=Decimal("4550.00"),
        stop_loss=Decimal(stop) if stop else None,
        take_profit=None,
        open_time_msc=1,
        magic=101,
        comment="",
        profit=Decimal(0),
        swap=Decimal(0),
        reason_raw=3,
    )


def gone(command: ManagementCommand) -> GoneProof:
    """La position de la commande absente de deux lectures distinctes, à 10 s d'intervalle sur les deux horloges."""
    first = PositionsSnapshot(
        account_ref=command.account_ref, reading_id=uuid7(), at=NOW, monotonic=0.0, tickets=frozenset()
    )
    second = PositionsSnapshot(
        account_ref=command.account_ref,
        reading_id=uuid7(),
        at=NOW + timedelta(seconds=10),
        monotonic=10.0,
        tickets=frozenset(),
    )
    return GoneProof(position_ticket=command.position_ticket or 0, first=first, second=second)


def selling() -> ManagementCommand:
    data = moving_stop().model_dump() | {
        "position_side": Side.SELL,
        "current_stop_loss": Decimal("4570.00"),
        "new_stop_loss": Decimal("4560.00"),
    }
    return ManagementCommand.model_validate(data)


# --- stop déplacé (achat : stop lu 4530.10, demandé 4540.00 ; vente : 4570.00, demandé 4560.00) ----------------------


@pytest.mark.parametrize(
    ("command", "found", "status", "closes"),
    [
        (moving_stop(), position("4540.00"), S.SENT, True),
        (selling(), position("4560.00", side=Side.SELL), S.SENT, True),
        # plus serré que demandé : une demande en retard pourrait encore l'élargir jusqu'au niveau demandé
        (moving_stop(), position("4541.00"), S.UNKNOWN, False),
        (selling(), position("4559.00", side=Side.SELL), S.UNKNOWN, False),
        # plus large, inchangé ou absent : rien n'est établi
        (moving_stop(), position("4530.10"), S.UNKNOWN, False),
        (moving_stop(), position("4539.99"), S.UNKNOWN, False),
        (selling(), position("4560.01", side=Side.SELL), S.UNKNOWN, False),
        (moving_stop(), position(None), S.UNKNOWN, False),
        # lecture qui contredit la commande
        (moving_stop(), position("4540.00", side=Side.SELL), S.UNKNOWN, False),
        (moving_stop(), position("4540.00", symbol="EURUSD"), S.UNKNOWN, False),
    ],
)
def test_a_stop_move_is_settled_by_reading_the_position(
    command: ManagementCommand, found: BrokerPosition, status: CommandStatus, closes: bool
) -> None:
    others = (position("1.00", ticket=1), position("4540.00", ticket=2))
    settlement = settle_stop_move(command, (*others, found))
    assert (settlement.status, settlement.closes) == (status, closes)
    assert settlement.reason


def test_a_position_that_is_gone_stops_blocking_on_two_readings_but_proves_nothing() -> None:
    # une seule lecture sans la position : elle peut être vide avant la synchronisation, l'entrée bloque encore
    single = settle_stop_move(moving_stop(), (position("4540.00", ticket=2),))
    assert (single.status, single.closes) == (S.UNKNOWN, False)
    # deux lectures : le stop a pu être déplacé puis touché ; ni SENT ni FAILED n'est établi
    settlement = settle_stop_move_gone(moving_stop(), gone(moving_stop()))
    assert (settlement.status, settlement.closes) == (S.UNKNOWN, True)


def test_each_finding_has_its_own_reason() -> None:
    found = [(), *((position(stop),) for stop in ("4540.00", "4541.00", "4530.10", None))]
    assert len({settle_stop_move(moving_stop(), positions).reason for positions in found}) == len(found)


def test_tighter_depends_on_the_side() -> None:
    def why(command: ManagementCommand, stop: str, side: Side) -> str:
        return settle_stop_move(command, (position(stop, side=side),)).reason

    assert why(moving_stop(), "4541.00", Side.BUY) == why(selling(), "4559.00", Side.SELL)
    assert why(moving_stop(), "4539.00", Side.BUY) == why(selling(), "4561.00", Side.SELL)


@pytest.mark.parametrize("make", [closing, cancelling])
def test_reading_a_stop_settles_nothing_else(make: Callable[[], ManagementCommand]) -> None:
    with pytest.raises(ValueError, match="MOVE_STOP"):
        settle_stop_move(make(), ())


# --- annulation ------------------------------------------------------------------------------------------------------


def order(state: OrderState, ticket: int = 777) -> BrokerOrder:
    done = state not in (OrderState.STARTED, OrderState.PLACED, OrderState.PARTIAL)
    return BrokerOrder(
        ticket=ticket,
        symbol="XAUUSD",
        order_type=BrokerOrderType.BUY_LIMIT,
        state=state,
        volume_initial=Decimal("0.01"),
        volume_current=Decimal("0.01"),
        price_open=Decimal("4540.00"),
        stop_loss=Decimal("4530.10"),
        take_profit=None,
        setup_time_msc=1,
        done_time_msc=2 if done else None,
        time_policy=TimePolicy.GTC,
        expiration=None,
        filling=FillingPolicy.RETURN,
        magic=101,
        comment="",
        position_ticket=None,
        reason_raw=3,
    )


@pytest.mark.parametrize(
    ("still_open", "history", "status"),
    [
        ((), (order(OrderState.CANCELED),), S.SENT),
        ((), (order(OrderState.FILLED),), S.FAILED),
        ((), (order(OrderState.EXPIRED),), S.FAILED),
        ((order(OrderState.PLACED),), (), S.UNKNOWN),
        ((), (), S.UNKNOWN),
        ((), (order(OrderState.CANCELED, ticket=1),), S.UNKNOWN),
        ((), (order(OrderState.REJECTED),), S.UNKNOWN),
        ((order(OrderState.PLACED),), (order(OrderState.CANCELED),), S.UNKNOWN),  # lectures contradictoires
    ],
)
def test_a_cancellation_is_settled_by_reading_the_order(
    still_open: tuple[BrokerOrder, ...], history: tuple[BrokerOrder, ...], status: CommandStatus
) -> None:
    settlement = settle_cancellation(cancelling(), still_open, history)
    assert settlement.status is status
    assert settlement.closes is (status is not S.UNKNOWN)
    assert settlement.reason


@pytest.mark.parametrize("make", [closing, moving_stop])
def test_reading_an_order_settles_nothing_else(make: Callable[[], ManagementCommand]) -> None:
    with pytest.raises(ValueError, match="CANCEL_PENDING"):
        settle_cancellation(make(), (), ())


# --- registre des issues inconnues -----------------------------------------------------------------------------------


def opened(command: ManagementCommand) -> tuple[OutstandingBook, AuditTrail]:
    audit = AuditTrail()
    book = OutstandingBook(audit)
    query = ReconcileQuery(
        comment=order_comment(command.command_id),
        magic=command.magic,
        symbol=command.symbol,
        volume=command.position_volume_lots or Decimal("0.01"),
        window_start=0,
        window_end=60,
    )
    ticket = command.position_ticket if command.action is ManagementAction.MOVE_STOP else None
    book.open(command.command_id, query, opened_at=NOW, stop_move_of=ticket)
    return book, audit


def test_a_closure_without_proof_is_audited_as_such() -> None:
    command = moving_stop()
    book, audit = opened(command)
    settlement = settle_stop_move_gone(command, gone(command))
    assert book.apply(command.command_id, settlement)
    assert not book.blocking
    category, action, subject, payload = audit.events[-1]
    assert (category, subject) == ("ORDER", str(command.command_id))
    assert action == "order.outcome.no_longer_blocking"  # jamais « order.reconciled » : l'issue n'est pas établie
    assert payload == {"status": "UNKNOWN", "reason": settlement.reason}


def test_a_proven_settlement_is_audited_as_reconciled() -> None:
    command = moving_stop()
    book, audit = opened(command)
    assert book.apply(command.command_id, settle_stop_move(command, (position("4540.00"),)))
    assert not book.blocking and audit.events[-1][1] == "order.reconciled"


def test_a_tighter_stop_blocks_then_the_position_disappears() -> None:
    command = moving_stop()
    book, audit = opened(command)
    assert not book.apply(command.command_id, settle_stop_move(command, (position("4541.00"),)))
    assert book.blocking and audit.events[-1][1] == "order.reconciliation.open"
    assert not book.apply(command.command_id, settle_stop_move(command, ()))  # une lecture sans la position
    assert book.apply(command.command_id, settle_stop_move_gone(command, gone(command)))
    assert not book.blocking and audit.events[-1][1] == "order.outcome.no_longer_blocking"


@pytest.mark.parametrize("stop", ["4530.10", "4541.00", None])
def test_an_unproven_stop_blocks_until_the_owner_decides_never_until_a_delay(stop: str | None) -> None:
    command = moving_stop()
    book, _ = opened(command)
    for _ in range(50):
        assert not book.apply(command.command_id, settle_stop_move(command, (position(stop),)))
        assert book.blocking
    book.resolve(
        OwnerResolution(
            command_id=command.command_id,
            status=ReconcileStatus.NOT_EXECUTED,
            order_ticket=None,
            evidence="stop relu dans le terminal",
            decided_by="owner",
            decided_at=NOW + timedelta(days=30),
        )
    )
    assert not book.blocking


def test_the_owner_cannot_decide_before_any_reading() -> None:
    command = moving_stop()
    book, _ = opened(command)
    resolution = OwnerResolution(
        command_id=command.command_id,
        status=ReconcileStatus.NOT_EXECUTED,
        order_ticket=None,
        evidence="vu dans le terminal",
        decided_by="owner",
        decided_at=NOW,
    )
    with pytest.raises(OutstandingError):
        book.resolve(resolution)
    assert book.blocking


def test_a_command_absent_from_the_register_cannot_be_applied() -> None:
    with pytest.raises(OutstandingError):
        OutstandingBook(AuditTrail()).apply(uuid7(), settle_stop_move(moving_stop(), ()))


# --- état de la commande ---------------------------------------------------------------------------------------------


def dispatcher(world: World, doubts: Callable[[str], tuple[str, ...]] | None = None) -> Dispatcher:
    return Dispatcher(
        journal=world,
        verify=world.verify,
        prepare=world.prepare,
        entry_doubts=doubts or world.entry_doubts,
        stop_move_unknown=world.stop_move_unknown,
        stop_state=world.stop_state,
        clock=world.clock,
        modifications=no_previous_modification(),
    )


@pytest.mark.parametrize(
    ("settlement", "expected"),
    [
        (Settlement(status=S.SENT, closes=True, reason="r"), S.SENT),
        (Settlement(status=S.FAILED, closes=True, reason="r"), S.FAILED),
        (Settlement(status=S.UNKNOWN, closes=True, reason="r"), S.UNKNOWN),
        (Settlement(status=S.UNKNOWN, closes=False, reason="r"), S.UNKNOWN),
    ],
)
def test_the_command_records_only_what_is_proven(settlement: Settlement, expected: CommandStatus) -> None:
    world = World(moving_stop(), status=S.UNKNOWN)
    assert dispatcher(world).apply(world.command, settlement) is expected
    assert world.current is expected
    assert len(world.moves) == (0 if expected is S.UNKNOWN else 1) and world.sends == 0


@pytest.mark.parametrize("status", [s for s in S if s is not S.UNKNOWN])
def test_a_settlement_applies_only_to_an_unknown_command(status: CommandStatus) -> None:
    world = World(moving_stop(), status=status)
    with pytest.raises(TransitionError):
        dispatcher(world).apply(world.command, Settlement(status=S.SENT, closes=True, reason="r"))
    assert world.current is status


@pytest.mark.parametrize("status", [S.SENT, S.FAILED])
def test_a_proven_settlement_always_closes(status: CommandStatus) -> None:
    with pytest.raises(ValueError, match="closes"):
        Settlement(status=status, closes=False, reason="r")


# --- un seul déplacement de stop à l'issue inconnue par position -----------------------------------------------------


def test_the_register_knows_which_positions_have_an_unknown_stop_move() -> None:
    command = moving_stop()
    book, _ = opened(command)
    assert book.stop_move_unknown(555) and not book.stop_move_unknown(556)
    book.apply(command.command_id, settle_stop_move(command, (position("4541.00"),)))
    assert book.stop_move_unknown(555)  # toujours inconnu
    book.apply(command.command_id, settle_stop_move(command, (position("4540.00"),)))
    assert not book.stop_move_unknown(555)


@pytest.mark.parametrize("unknown", [cancelling(), closing()])
def test_other_unknown_outcomes_are_not_stop_moves(unknown: ManagementCommand) -> None:
    book, _ = opened(unknown)
    assert book.blocking and not book.stop_move_unknown(555)


# --- une issue inconnue ne retient jamais une sortie -----------------------------------------------------------------


@pytest.mark.parametrize("unknown", [moving_stop(), cancelling(), closing()])
def test_an_unknown_outcome_never_blocks_a_close_of_the_same_position(unknown: ManagementCommand) -> None:
    book, _ = opened(unknown)

    def doubts(account_ref: str) -> tuple[str, ...]:
        return ("issue inconnue",) if book.blocking else ()

    cases: tuple[tuple[Callable[[], Command], int], ...] = ((closing, 1), (entry, 0))
    for make, sends in cases:
        world = World(make())
        dispatcher(world, doubts).dispatch(world.command)
        assert world.sends == sends
    assert book.blocking
