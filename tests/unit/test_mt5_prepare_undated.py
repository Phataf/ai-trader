"""Préparer sans heure fiable (``traderia.mt5.prepare``) : une fermeture part sur un prix prouvé vivant ; une entrée et
un déplacement de stop sont refusés, avec leur motif. Et l'échéance d'un ordre en attente au changement d'heure (R8).

``FakeBroker`` seulement ; cela ne dit rien de XM.
"""

from __future__ import annotations

import dataclasses
from datetime import UTC, datetime, timedelta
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
from traderia.core import clock_changes
from traderia.core.contracts import DataOrigin, Side
from traderia.core.contracts.enums import ManagementAction, OrderType
from traderia.core.ports import FixedClock, TimePolicy
from traderia.mt5.prepare import UndatedPrice

pytestmark = pytest.mark.unit

CLOSES = [ManagementAction.CLOSE, ManagementAction.PARTIAL_CLOSE]
AUTUMN = datetime(2027, 10, 31, 1, 0, tzinfo=UTC)  # fin de l'heure d'été en Europe


@pytest.fixture
def bench() -> Bench:
    return Bench()


def undated(**over: Any) -> UndatedPrice:
    base: dict[str, Any] = {
        "account_ref": ACCOUNT,
        "symbol": FX,
        "bid": D("1.08000"),
        "ask": D("1.08010"),
        "data_origin": DataOrigin.SIMULATED,
        "unchanged_seconds": 2.0,
    }
    return UndatedPrice(**{**base, **over})


# --- fermetures -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("action", CLOSES)
@pytest.mark.parametrize("side", [BUY, SELL])
def test_a_close_without_an_hour_is_the_same_request(bench: Bench, side: Side, action: ManagementAction) -> None:
    ticket = bench.hold(side)
    command = managing(action, ticket, position_side=side, current_stop_loss=None)
    dated = bench.prepare(command)
    request = bench.prepare(command, tick=None, undated=undated())
    assert request == dated
    sent(bench, request)
    assert sum(p.volume for p in bench.broker.positions()) == (
        Decimal(0) if action is ManagementAction.CLOSE else D("0.02")
    )


@pytest.mark.parametrize("action", CLOSES)
@pytest.mark.parametrize(
    ("over", "expected"),
    [
        ({"unchanged_seconds": None}, "PRICE_UNPROVEN"),  # première lecture après un démarrage
        ({"unchanged_seconds": LIMITS.quote_max_age_seconds + 0.1}, "PRICE_UNPROVEN"),
        ({"unchanged_seconds": -0.1}, "PRICE_UNPROVEN"),
        ({"unchanged_seconds": float("nan")}, "PRICE_UNPROVEN"),
        ({"account_ref": "xm-demo-b"}, "PRICE_FOREIGN"),
        ({"symbol": "OTHERFX"}, "PRICE_FOREIGN"),
        ({"data_origin": DataOrigin.EXTERNAL_HISTORICAL}, "NOT_SIMULATED"),
    ],
)
def test_a_close_never_leaves_on_an_unproven_price(
    bench: Bench, action: ManagementAction, over: dict[str, Any], expected: str
) -> None:
    command = managing(action, bench.hold(), current_stop_loss=None)
    assert code(lambda: bench.prepare(command, tick=None, undated=undated(**over))) == expected


def test_a_price_proven_at_the_very_limit_of_its_age_is_enough(bench: Bench) -> None:
    command = managing(ManagementAction.CLOSE, bench.hold(), current_stop_loss=None)
    bench.prepare(command, tick=None, undated=undated(unchanged_seconds=float(LIMITS.quote_max_age_seconds)))


def test_without_any_price_a_close_is_refused_as_before(bench: Bench) -> None:
    command = managing(ManagementAction.CLOSE, bench.hold(), current_stop_loss=None)
    assert code(lambda: bench.prepare(command, tick=None)) == "PRICE_MISSING"


@pytest.mark.parametrize("unchanged", [None, 999.0])
def test_outside_a_close_the_hour_is_the_reason_whatever_the_proof(bench: Bench, unchanged: float | None) -> None:
    price = undated(unchanged_seconds=unchanged)
    for command in (entry(BUY), managing(ManagementAction.MOVE_STOP, bench.hold())):
        assert code(partial(bench.prepare, command, tick=None, undated=price)) == "PRICE_UNDATED"


def test_a_dated_price_is_used_first_and_needs_no_proof(bench: Bench) -> None:
    """Marché calme : l'heure est connue, le vieux prix suffit à fermer, comme avant."""
    command = managing(ManagementAction.CLOSE, bench.hold(), current_stop_loss=None)
    request = bench.prepare(command, undated=undated(bid=D("1.00000"), unchanged_seconds=None))
    assert request.price == D("1.08000")


# --- le reste ---------------------------------------------------------------------------------------------------------


def test_an_entry_without_an_hour_is_refused_by_name(bench: Bench) -> None:
    for command in (entry(BUY), entry(SELL), pending(BUY, OrderType.LIMIT, "1.07900")):
        assert code(partial(bench.prepare, command, tick=None, undated=undated())) == "PRICE_UNDATED"


def test_a_stop_does_not_move_without_an_hour(bench: Bench) -> None:
    command = managing(ManagementAction.MOVE_STOP, bench.hold())
    bench.prepare(command)
    assert code(lambda: bench.prepare(command, tick=None, undated=undated())) == "PRICE_UNDATED"


def test_a_cancellation_reads_neither_price_nor_specification(bench: Bench) -> None:
    sent(bench, bench.prepare(pending(BUY, OrderType.LIMIT, "1.07900")))
    (order,) = bench.broker.open_orders()
    sent(bench, bench.prepare(cancelling(order.ticket), tick=None, spec=None))
    assert bench.broker.open_orders() == ()


# --- échéance d'un ordre en attente (R8) ------------------------------------------------------------------------------


def limit_order(bench: Bench, *, expires: datetime) -> Any:
    now = bench.clock.now()
    return pending(
        BUY,
        OrderType.LIMIT,
        "1.07900",
        created_at=now,
        expires_at=now + timedelta(seconds=30),
        pending_expires_at=expires,
    )


@pytest.fixture
def evening(bench: Bench) -> Bench:
    """La veille au soir du changement d'heure, avec un prix de ce moment-là."""
    made = Bench()
    assert isinstance(made.clock, FixedClock)
    made.clock.advance((AUTUMN - timedelta(hours=5) - made.clock.now()).total_seconds())
    return made


def test_an_expiry_across_a_clock_change_is_refused_by_name(evening: Bench) -> None:
    before = limit_order(evening, expires=AUTUMN - timedelta(seconds=1))
    assert evening.prepare(before).time_policy is TimePolicy.SPECIFIED
    for expires in (AUTUMN, AUTUMN + timedelta(hours=3)):
        command = limit_order(evening, expires=expires)
        assert code(partial(evening.prepare, command)) == "EXPIRY_CROSSES_CLOCK_CHANGE"


def test_without_zone_data_a_server_expiry_is_refused(bench: Bench, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clock_changes, "ZONES", ("Nowhere/Missing",))
    command = pending(BUY, OrderType.LIMIT, "1.07900")
    assert code(lambda: bench.prepare(command)) == "EXPIRY_CLOCK_UNKNOWN"


def test_a_symbol_without_a_server_expiry_is_left_as_it_was(monkeypatch: pytest.MonkeyPatch) -> None:
    """Le système annule lui-même, à l'heure UTC : aucun écart n'est ajouté, donc rien à refuser."""
    monkeypatch.setattr(clock_changes, "ZONES", ("Nowhere/Missing",))
    request = Bench(expiration_flags_raw=1).prepare(pending(BUY, OrderType.LIMIT, "1.07900"))
    assert (request.time_policy, request.expiration) == (TimePolicy.GTC, None)


@pytest.mark.parametrize(
    ("bid", "ask"), [("0", "1.1"), ("1.1", "0"), ("-1.1", "1.1"), ("1.2", "1.1"), ("NaN", "1.1"), ("1.1", "Infinity")]
)
def test_an_impossible_undated_price_does_not_exist(bid: str, ask: str) -> None:
    with pytest.raises(ValueError):
        undated(bid=D(bid), ask=D(ask))


def test_a_price_without_a_spread_is_possible() -> None:
    assert undated(bid=D("1.1"), ask=D("1.1")).lives(5)


def test_an_undated_price_has_no_hour_to_offer() -> None:
    assert {field.name for field in dataclasses.fields(UndatedPrice)} == {
        "account_ref",
        "symbol",
        "bid",
        "ask",
        "data_origin",
        "unchanged_seconds",
    }
