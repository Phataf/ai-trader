"""Le service simulé entier, quand la liste des ordres en attente manque ou montre un ordre inconnu.

Les sorties partent, la passerelle se rouvre pour elles, et aucune entrée ne part. Une annulation ne vise qu'un ordre
lu ; elle ne dit jamais « disparu » d'un ordre qui n'a pas pu se lire. Vraie composition, base en mémoire, courtier
factice.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.factories import management
from tests.simulated_service_support import EURUSD, Bench
from tests.simulation_support import SESSION
from tests.unit.test_simulated_exits_without_hour import open_tickets, opened, second
from traderia.core.contracts import ManagementCommand, Side
from traderia.core.contracts.enums import CommandStatus, ManagementAction
from traderia.core.ports import (
    BrokerError,
    BrokerOrder,
    BrokerOrderType,
    BrokerRequest,
    FillingPolicy,
    TimePolicy,
    TradeAction,
)
from traderia.mt5.errors import UnknownOrder, UnknownOrdersError
from traderia.runtime.simulated_service import RunningSession

pytestmark = pytest.mark.unit

STRANGE = 987
ABSENT = BrokerError("lecture")
INCOMPLETE = UnknownOrdersError(readable=(), unknown={STRANGE: UnknownOrder.STOP_LIMIT})
FAILURES = pytest.mark.parametrize("error", [ABSENT, INCOMPLETE], ids=["absente", "incomplete"])


@pytest.fixture
def bench(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Bench:
    return Bench(monkeypatch, tmp_path)


class Orders:
    """La liste des ordres du courtier d'une session. ``error`` : ce qu'elle lève, tant que ``fails`` le dit."""

    def __init__(self, running: RunningSession, monkeypatch: pytest.MonkeyPatch) -> None:
        self.error: Exception | None = None
        self.fails: Callable[[], bool] = lambda: True
        broker = running.account.broker
        listed = broker.open_orders

        def read(**kwargs: Any) -> tuple[BrokerOrder, ...]:
            if self.error is not None and self.fails():
                raise self.error
            return listed(**kwargs)

        monkeypatch.setattr(broker, "open_orders", read)


def started(bench: Bench) -> RunningSession:
    bench.sign(SESSION)
    running = bench.service().start(SESSION)
    bench.run(running, 2)
    return running


def shut(running: RunningSession) -> None:
    """Comme après une écriture du journal en échec : seule une reconstruction rouvre la passerelle."""
    gateway = running.account.steps._parts.gateway
    gateway._close()
    assert not gateway.exits_open


def handed(bench: Bench, running: RunningSession, **asked: Any) -> ManagementCommand:
    """Aucun code n'émet encore cette commande en simulation : l'essai la signe et la donne au répartiteur."""
    info, now = running.account.broker.account_info(), bench.clock.now()
    command = running.account.keyring.sign(
        management(
            created_at=now,
            expires_at=now + timedelta(seconds=30),
            account_ref=SESSION,
            expected_login=info.login,
            expected_server=info.server,
            symbol=EURUSD,
            new_stop_loss=None,
            magic=bench.settings.service.broker.magic,
            key_id=running.account.keyring.active_key_id,
            **asked,
        )
    )
    bench.base.put(command)
    running.account.steps._parts.exit_sender._send(command)
    return command


@FAILURES
def test_a_requested_stop_closes_everything(bench: Bench, monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    running = opened(bench)
    second(bench, running)
    Orders(running, monkeypatch).error = error
    running.account.stop.ask()
    bench.run(running, 6)
    assert open_tickets(running) == set()
    closes = [state.status for state in bench.base.states.values() if state.kind == "management"]
    assert closes == [CommandStatus.FILLED, CommandStatus.FILLED]  # une seule fermeture par position


@FAILURES
def test_a_closed_gateway_reopens_for_the_exits(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    running = opened(bench)
    Orders(running, monkeypatch).error = error
    shut(running)
    running.account.stop.ask()
    bench.clock.advance(120)
    bench.run(running, 6)
    assert open_tickets(running) == set()


@FAILURES
def test_a_gateway_reopened_without_the_list_lets_no_entry_leave(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    running = started(bench)
    orders = Orders(running, monkeypatch)
    orders.error = error
    shut(running)
    bench.clock.advance(120)
    bench.run(running, 2)
    assert running.account.steps._parts.gateway.exits_open
    bench.publish(SESSION)
    bench.run(running, 5)
    assert running.account.broker.send_count == 0
    orders.error = None
    price = bench.market.bid  # l'autre sens : la première intention, même refusée, compte comme un doublon
    bench.publish(SESSION, side=Side.SELL, stop_loss=price + Decimal("0.00100"), take_profit=price - Decimal("0.00300"))
    bench.run(running, 3)
    assert running.account.broker.send_count == 1


@FAILURES
def test_an_entry_already_signed_does_not_leave_either(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """La liste était complète au contrôle de l'entrée ; elle ne l'est plus juste avant l'envoi."""
    running = started(bench)
    orders = Orders(running, monkeypatch)
    orders.error, orders.fails = error, lambda: bool(bench.base.commands_)
    bench.publish(SESSION)
    bench.run(running, 3)
    assert bench.statuses(SESSION) == [("order", CommandStatus.REJECTED)]
    assert running.account.broker.send_count == 0


@FAILURES
def test_a_partial_close_leaves_too(bench: Bench, monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
    running = started(bench)
    stop = Decimal("1.09000")
    ticket = running.account.broker.inject_position(
        EURUSD, Side.BUY, Decimal("0.03"), stop_loss=stop, magic=bench.settings.service.broker.magic
    )
    Orders(running, monkeypatch).error = error
    handed(
        bench,
        running,
        action=ManagementAction.PARTIAL_CLOSE,
        position_ticket=ticket,
        position_side=Side.BUY,
        position_volume_lots=Decimal("0.03"),
        current_stop_loss=stop,
        close_volume_lots=Decimal("0.01"),
    )
    (left,) = running.account.broker.positions()
    assert (left.ticket, left.volume) == (ticket, Decimal("0.02"))


# --- annulation -------------------------------------------------------------------------------------------------------


def resting(bench: Bench, running: RunningSession) -> BrokerOrder:
    price = bench.market.bid - Decimal("0.00200")
    broker = running.account.broker
    broker.send(
        BrokerRequest(
            action=TradeAction.PENDING,
            symbol=EURUSD,
            order_type=BrokerOrderType.BUY_LIMIT,
            volume=Decimal("0.01"),
            price=price,
            stop_loss=price - Decimal("0.00100"),
            magic=bench.settings.service.broker.magic,
            comment="tia:ABCDEFGHIJKL",
            filling=FillingPolicy.RETURN,
            time_policy=TimePolicy.GTC,
        )
    )
    (order,) = broker.open_orders()
    return order


def cancelled(bench: Bench, running: RunningSession, order: BrokerOrder) -> ManagementCommand:
    return handed(
        bench,
        running,
        action=ManagementAction.CANCEL_PENDING,
        order_ticket=order.ticket,
        position_ticket=None,
        position_side=None,
        position_volume_lots=None,
        current_stop_loss=None,
    )


def test_an_order_read_beside_an_unknown_one_is_cancelled(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    running = started(bench)
    order = resting(bench, running)
    orders = Orders(running, monkeypatch)
    orders.error = UnknownOrdersError(readable=(order,), unknown={STRANGE: UnknownOrder.STOP_LIMIT})
    cancel = cancelled(bench, running, order)
    assert bench.base.states[cancel.command_id].status is CommandStatus.SENT
    orders.error = None
    assert running.account.broker.open_orders() == ()


def being_removed(order: BrokerOrder) -> Exception:
    return UnknownOrdersError(readable=(), unknown={order.ticket: UnknownOrder.CHANGING})


def not_among_those_read(_order: BrokerOrder) -> Exception:
    return INCOMPLETE


def no_list(_order: BrokerOrder) -> Exception:
    return ABSENT


@pytest.mark.parametrize("why", [being_removed, not_among_those_read, no_list])
def test_an_order_that_was_not_read_is_neither_cancelled_nor_said_gone(
    bench: Bench, monkeypatch: pytest.MonkeyPatch, why: Callable[[BrokerOrder], Exception]
) -> None:
    running = started(bench)
    order = resting(bench, running)
    orders = Orders(running, monkeypatch)
    orders.error = why(order)
    cancel = cancelled(bench, running, order)
    assert bench.base.states[cancel.command_id].status is CommandStatus.REJECTED  # rien n'est parti
    orders.error = None
    assert running.account.broker.open_orders() == (order,)
