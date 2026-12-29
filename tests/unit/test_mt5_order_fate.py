"""Ce qu'est devenu un ordre d'ouverture qui n'est plus en attente (``mt5.order_fate``)."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from tests.unit.test_mt5_reconcile import order, position
from traderia.core.contracts.enums import Side
from traderia.core.ports import BrokerDeal, BrokerOrder, DealEntryRaw, OrderState
from traderia.mt5.order_fate import OrderEnd, order_fate, whole_history

pytestmark = pytest.mark.unit

HELD = position(41)
NUMBER, WHOLE = HELD.identifier, Decimal("0.02")
HALF = WHOLE / 2
WAITING = replace(order(NUMBER), volume_initial=WHOLE, volume_current=WHOLE, state=OrderState.PLACED)


def deal(entry: DealEntryRaw, volume: Decimal, *, order_ticket: int = NUMBER, born: int | None = NUMBER) -> BrokerDeal:
    return BrokerDeal(
        ticket=1,
        order_ticket=order_ticket,
        position_ticket=born,
        time_msc=0,
        type_raw=0 if HELD.side is Side.BUY else 1,
        entry_raw=int(entry),
        reason_raw=0,
        symbol=HELD.symbol,
        volume=volume,
        price=Decimal(1900),
        profit=Decimal(0),
        commission=Decimal(0),
        swap=Decimal(0),
        fee=Decimal(0),
        magic=HELD.magic,
        comment="",
    )


IN, OUT = deal(DealEntryRaw.IN, WHOLE), deal(DealEntryRaw.OUT, WHOLE, order_ticket=99)
FILLED = replace(WAITING, state=OrderState.FILLED, volume_current=Decimal(0))
CANCELED = replace(WAITING, state=OrderState.CANCELED)


@pytest.mark.parametrize("state", [OrderState.CANCELED, OrderState.EXPIRED, OrderState.REJECTED])
def test_an_order_over_without_any_deal_opened_nothing(state: OrderState) -> None:
    fate = order_fate(NUMBER, history=[replace(WAITING, state=state)], deals=[OUT], positions=[])
    assert fate is not None and (fate.end, fate.positions) == (OrderEnd.NOTHING_OPENED, frozenset())


def test_a_filled_order_names_the_position_that_is_shown() -> None:
    fate = order_fate(NUMBER, history=[FILLED], deals=[IN], positions=[HELD])
    assert fate is not None and (fate.end, fate.positions) == (OrderEnd.POSITION_SEEN, frozenset({NUMBER}))


def test_the_ticket_of_the_position_may_have_changed() -> None:
    fate = order_fate(NUMBER, history=[FILLED], deals=[IN], positions=[replace(HELD, ticket=7001)])
    assert fate is not None and fate.end is OrderEnd.POSITION_SEEN


def test_a_position_not_shown_yet_proves_nothing() -> None:
    assert order_fate(NUMBER, history=[FILLED], deals=[IN], positions=[]) is None
    other = replace(HELD, ticket=7001, identifier=7001)
    assert order_fate(NUMBER, history=[FILLED], deals=[IN], positions=[other]) is None


@pytest.mark.parametrize("entry", [DealEntryRaw.OUT, DealEntryRaw.OUT_BY])
def test_a_position_closed_in_full_is_over(entry: DealEntryRaw) -> None:
    parts = [deal(entry, HALF, order_ticket=98), deal(entry, HALF, order_ticket=99)]
    fate = order_fate(NUMBER, history=[FILLED], deals=[IN, *parts], positions=[])
    assert fate is not None and (fate.end, fate.positions) == (OrderEnd.POSITION_CLOSED, frozenset({NUMBER}))
    assert order_fate(NUMBER, history=[FILLED], deals=[IN, parts[0]], positions=[]) is None


def test_the_close_of_another_position_does_not_count() -> None:
    assert order_fate(NUMBER, history=[FILLED], deals=[IN, replace(OUT, position_ticket=7001)], positions=[]) is None


def test_a_reversal_is_not_a_close() -> None:
    turned = replace(OUT, entry_raw=int(DealEntryRaw.INOUT))
    assert order_fate(NUMBER, history=[FILLED], deals=[IN, turned], positions=[]) is None


def test_a_partly_filled_then_cancelled_order_opened_a_position() -> None:
    cancelled = replace(CANCELED, volume_current=HALF)
    half = replace(IN, volume=HALF)
    fate = order_fate(NUMBER, history=[cancelled], deals=[half], positions=[HELD])
    assert fate is not None and fate.end is OrderEnd.POSITION_SEEN


@pytest.mark.parametrize(
    ("last", "deals"),
    [
        (FILLED, []),
        (FILLED, [replace(IN, volume=HALF)]),
        (CANCELED, [replace(IN, volume=HALF)]),
        (replace(CANCELED, volume_current=HALF), []),
        (replace(FILLED, volume_current=WHOLE), []),
        (FILLED, [replace(IN, position_ticket=None)]),
    ],
    ids=["sans-transaction", "la-moitie", "annule-mais-execute", "volume-sans-trace", "rien-d-execute", "sans-numero"],
)
def test_volumes_that_disagree_prove_nothing(last: BrokerOrder, deals: list[BrokerDeal]) -> None:
    assert order_fate(NUMBER, history=[last], deals=deals, positions=[HELD]) is None


def test_an_order_that_is_not_found_or_not_over_proves_nothing() -> None:
    assert order_fate(NUMBER, history=[], deals=[], positions=[]) is None
    assert order_fate(NUMBER, history=[replace(CANCELED, ticket=7001)], deals=[], positions=[]) is None
    for state in set(OrderState) - {OrderState.CANCELED, OrderState.EXPIRED, OrderState.REJECTED, OrderState.FILLED}:
        assert order_fate(NUMBER, history=[replace(WAITING, state=state)], deals=[], positions=[]) is None


def test_the_whole_history_is_asked_even_from_the_farthest_time_zone() -> None:
    now = datetime(2026, 12, 25, 10, 0, tzinfo=UTC)
    assert whole_history(now) == (0, int(datetime(2026, 12, 26, 0, 0, 1, tzinfo=UTC).timestamp()))
