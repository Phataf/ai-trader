"""Fermer sans prix du symbole (``prepare_request``, option ``close_at_last_price`` ; ADR 0058, § 8).

Sans l'option, la règle d'aujourd'hui reste : pas de prix vivant, pas de fermeture. Avec elle, une fermeture part au
dernier prix connu du symbole, sinon au dernier prix de la position. Chaque cas est éprouvé dans les deux positions.
Une entrée et un déplacement de stop gardent leurs refus.

``FakeBroker`` seulement ; cela ne dit rien de XM.
"""

from __future__ import annotations

import dataclasses
import inspect
from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from functools import partial
from typing import Any

import pytest

from tests.fake_broker_support import FX
from tests.unit.test_mt5_prepare import (
    ACCOUNT,
    BUY,
    LIMITS,
    SELL,
    Bench,
    D,
    cancelling,
    code,
    entry,
    managing,
    pending,
    sent,
)
from traderia.core.contracts import DataOrigin, ManagementCommand, OrderCommand, Side
from traderia.core.contracts.enums import ManagementAction, OrderType
from traderia.core.ports import BrokerRequest
from traderia.mt5.prepare import Readings, UndatedPrice, prepare_request

pytestmark = pytest.mark.unit

CLOSES = [ManagementAction.CLOSE, ManagementAction.PARTIAL_CLOSE]
IMPOSSIBLE = ["0", "-1.08", "NaN", "Infinity"]


@pytest.fixture
def bench() -> Bench:
    return Bench()


def undated(unchanged: float | None, **over: Any) -> UndatedPrice:
    base: dict[str, Any] = {
        "account_ref": ACCOUNT,
        "symbol": FX,
        "bid": D("1.07900"),
        "ask": D("1.07910"),
        "data_origin": DataOrigin.SIMULATED,
        "unchanged_seconds": unchanged,
    }
    return UndatedPrice(**{**base, **over})


def lenient(command: OrderCommand | ManagementCommand, readings: Readings) -> BrokerRequest:
    return prepare_request(command, readings, LIMITS, close_at_last_price=True)


def strict(command: OrderCommand | ManagementCommand, readings: Readings) -> BrokerRequest:
    return prepare_request(command, readings, LIMITS)


def closing(bench: Bench, side: Side = BUY, action: ManagementAction = ManagementAction.CLOSE) -> ManagementCommand:
    return managing(action, bench.hold(side), position_side=side, current_stop_loss=None)


def valued(bench: Bench, price: str) -> Readings:
    """Aucun prix du symbole ; la position porte celui-ci."""
    (held,) = bench.broker.positions()
    return bench.readings(tick=None, positions=(dataclasses.replace(held, current_price=Decimal(price)),))


# --- aucun prix du symbole --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("action", CLOSES)
@pytest.mark.parametrize("side", [BUY, SELL])
def test_a_close_leaves_at_the_last_price_of_the_position(bench: Bench, side: Side, action: ManagementAction) -> None:
    command = closing(bench, side, action)
    whole = strict(command, bench.readings())
    silent = valued(bench, "1.07950")
    assert code(lambda: strict(command, silent)) == "PRICE_MISSING"
    request = lenient(command, silent)
    assert request == dataclasses.replace(whole, price=D("1.07950"))
    assert request.deviation_points == command.max_deviation_points  # l'écart admis reste celui qui a été signé


@pytest.mark.parametrize("side", [BUY, SELL])
def test_the_price_the_terminal_gives_with_the_position_closes_it(bench: Bench, side: Side) -> None:
    command = closing(bench, side)
    sent(bench, lenient(command, bench.readings(tick=None)))
    assert bench.broker.positions() == ()


@pytest.mark.parametrize("action", CLOSES)
@pytest.mark.parametrize("price", IMPOSSIBLE)
def test_an_impossible_position_price_never_leaves(bench: Bench, price: str, action: ManagementAction) -> None:
    command = closing(bench, action=action)
    assert code(lambda: lenient(command, valued(bench, price))) == "POSITION_PRICE_MISSING"
    assert code(lambda: strict(command, valued(bench, price))) == "PRICE_MISSING"


@pytest.mark.parametrize("price", IMPOSSIBLE)
def test_the_price_of_the_position_is_not_judged_when_the_symbol_has_one(bench: Bench, price: str) -> None:
    command = closing(bench)
    readings = dataclasses.replace(valued(bench, price), tick=bench.readings().tick)
    assert lenient(command, readings) == strict(command, readings)


# --- heure du serveur en doute, et prix immobile ----------------------------------------------------------------------


@pytest.mark.parametrize("unchanged", [None, 6.0, 3600.0])
@pytest.mark.parametrize(("side", "price"), [(BUY, "1.07900"), (SELL, "1.07910")])
def test_a_close_leaves_at_the_last_known_price_of_the_symbol(
    bench: Bench, side: Side, price: str, unchanged: float | None
) -> None:
    command = closing(bench, side)
    still = bench.readings(tick=None, undated=undated(unchanged))
    assert code(lambda: strict(command, still)) == "PRICE_UNPROVEN"
    assert lenient(command, still).price == D(price)  # celui du symbole, pas celui de la position


def test_a_living_price_gives_the_same_request_with_or_without_the_option(bench: Bench) -> None:
    command = closing(bench)
    living = bench.readings(tick=None, undated=undated(1.0))
    assert lenient(command, living) == strict(command, living)


# --- ce qui retient encore une fermeture ------------------------------------------------------------------------------


def _without_specs(readings: Readings) -> Readings:
    return dataclasses.replace(readings, spec=None)


def _old_specs(readings: Readings) -> Readings:
    assert readings.spec is not None
    spec = readings.spec.model_copy(update={"captured_at": readings.now - timedelta(seconds=61)})
    return dataclasses.replace(readings, spec=spec)


def _foreign_specs(readings: Readings) -> Readings:
    assert readings.spec is not None
    return dataclasses.replace(readings, spec=readings.spec.model_copy(update={"account_ref": "xm-demo-b"}))


@pytest.mark.parametrize("price", ["1.07950", "0"])
@pytest.mark.parametrize(
    ("change", "expected"),
    [(_without_specs, "SPEC_MISSING"), (_old_specs, "SPEC_STALE"), (_foreign_specs, "SPEC_FOREIGN")],
)
def test_missing_or_old_specifications_are_named_first(
    bench: Bench, change: Callable[[Readings], Readings], expected: str, price: str
) -> None:
    """Le prix de la position peut manquer en même temps : c'est le motif le plus grave qui se dit."""
    command = closing(bench)
    assert code(lambda: lenient(command, change(valued(bench, price)))) == expected


@pytest.mark.parametrize(
    ("over", "expected"),
    [
        ({"account_ref": "xm-demo-b"}, "PRICE_FOREIGN"),
        ({"symbol": "GBPUSD"}, "PRICE_FOREIGN"),
        ({"data_origin": DataOrigin.EXTERNAL_HISTORICAL}, "NOT_SIMULATED"),
    ],
)
def test_the_price_of_another_account_symbol_or_origin_stays_refused(
    bench: Bench, over: dict[str, Any], expected: str
) -> None:
    command = closing(bench)
    readings = bench.readings(tick=None, undated=undated(None, **over))
    assert code(lambda: lenient(command, readings)) == expected


@pytest.mark.parametrize(
    ("over", "expected"),
    [({"positions": None}, "POSITIONS_UNREAD"), ({"positions": ()}, "POSITION_NOT_FOUND")],
)
def test_the_position_must_have_been_read_in_this_pass(bench: Bench, over: dict[str, Any], expected: str) -> None:
    command = closing(bench)
    assert code(lambda: lenient(command, bench.readings(tick=None, **over))) == expected


def test_a_changed_position_is_not_closed(bench: Bench) -> None:
    command = managing(ManagementAction.CLOSE, bench.hold(volume="0.02"), current_stop_loss=None)
    assert code(lambda: lenient(command, bench.readings(tick=None))) == "POSITION_CHANGED"


def test_an_old_reading_or_another_session_stays_refused(bench: Bench) -> None:
    command = closing(bench)
    silent = valued(bench, "1.07950")
    old = dataclasses.replace(silent, read_at=silent.now - timedelta(seconds=4))
    assert code(lambda: lenient(command, old)) == "READ_STALE"
    assert code(lambda: lenient(command, dataclasses.replace(silent, login=silent.login + 1))) == "SESSION_FOREIGN"
    origin = dataclasses.replace(silent, data_origin=DataOrigin.EXTERNAL_HISTORICAL)
    assert code(lambda: lenient(command, origin)) == "NOT_SIMULATED"


# --- rien d'autre ne change -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("over", "expected"),
    [
        ({"tick": None}, "PRICE_MISSING"),
        ({"tick": None, "undated": undated(None)}, "PRICE_UNDATED"),
        ({"tick": None, "undated": undated(1.0)}, "PRICE_UNDATED"),
    ],
)
def test_an_entry_or_a_stop_move_keeps_its_refusal(bench: Bench, over: dict[str, Any], expected: str) -> None:
    move = managing(ManagementAction.MOVE_STOP, bench.hold())
    for command in (entry(), pending(BUY, OrderType.LIMIT, "1.07900"), move):
        readings = bench.readings(**over)
        assert code(partial(strict, command, readings)) == expected
        assert code(partial(lenient, command, readings)) == expected


def test_with_a_dated_price_the_option_changes_no_request(bench: Bench) -> None:
    sent(bench, bench.prepare(pending(BUY, OrderType.LIMIT, "1.07900")))
    (order,) = bench.broker.open_orders()
    ticket = bench.hold()
    commands: list[OrderCommand | ManagementCommand] = [
        entry(),
        entry(SELL),
        pending(SELL, OrderType.LIMIT, "1.08100"),
        cancelling(order.ticket),
        *(managing(action, ticket) for action in (*CLOSES, ManagementAction.MOVE_STOP)),
    ]
    readings = bench.readings()
    assert [lenient(one, readings) for one in commands] == [strict(one, readings) for one in commands]


def test_the_option_is_off_unless_it_is_named() -> None:
    option = inspect.signature(prepare_request).parameters["close_at_last_price"]
    assert option.default is False and option.kind is inspect.Parameter.KEYWORD_ONLY
