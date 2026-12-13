"""Traduction d'une commande signée en demande au courtier (jalon 1.7, ``prepare``), sur ``FakeBroker`` seulement.

Rien n'est inventé : une lecture absente, périmée, d'un autre compte ou d'un autre symbole refuse la commande. Un
arrondi ne peut que rapprocher le stop. Le faux courtier accepte les demandes produites ; cela ne dit rien de XM.
"""

from __future__ import annotations

import ast
import dataclasses
import inspect
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.factories import command, management
from tests.fake_broker_support import FX, LOGIN, MAGIC, OFFSET_SECONDS, SERVER, START, fx_symbol, make_broker, quote
from traderia.core.contracts import DataOrigin, ManagementCommand, OrderCommand, Side, Tick, TradingMode
from traderia.core.contracts.enums import ManagementAction, ManagementReason, OrderType
from traderia.core.ports import (
    BrokerOrderType,
    BrokerRequest,
    FillingPolicy,
    FixedClock,
    OrderState,
    TimePolicy,
    TradeAction,
)
from traderia.mt5 import translate
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.prepare import PreparationLimits, PreparationRefusedError, Readings, prepare_request

pytestmark = pytest.mark.unit

ACCOUNT = "xm-demo-a"
LIMITS = PreparationLimits(
    read_max_age_seconds=3, quote_max_age_seconds=5, spec_max_age_seconds=60, clock_skew_seconds=2
)
BUY, SELL = Side.BUY, Side.SELL
GRID = Decimal("0.00005")  # pas de cotation plus large que le point : un stop signé peut tomber entre deux pas


def D(text: str) -> Decimal:  # noqa: N802
    return Decimal(text)


class Bench:
    """Faux courtier, prix et caractéristiques lus par la traduction du connecteur, comme le fera la passerelle."""

    def __init__(self, **symbol: Any) -> None:
        self.clock = FixedClock(START)
        self.broker: FakeBroker = make_broker(self.clock, symbols=(fx_symbol(**{"tick_size": GRID, **symbol}),))
        quote(self.broker, "1.08000", "1.08010")

    def readings(self, **over: Any) -> Readings:
        raw = self.broker.last_tick(FX)
        now = self.clock.now()
        tick = Tick(
            account_ref=ACCOUNT,
            symbol=FX,
            time_msc=raw.time_msc,
            time_utc=now,
            bid=raw.bid,
            ask=raw.ask,
            flags=0,
            data_origin=DataOrigin.SIMULATED,
        )
        spec = translate.symbol_spec(
            self.broker.symbol_info(FX),
            source=self.broker,
            mode=TradingMode.DEMO,
            account_ref=ACCOUNT,
            server=SERVER,
            captured_at=now,
        )
        base = Readings(
            now=now,
            read_at=now,
            account_ref=ACCOUNT,
            login=LOGIN,
            server=SERVER,
            data_origin=self.broker.data_origin,
            spec=spec,
            tick=tick,
            positions=self.broker.positions(),
            orders=self.broker.open_orders(),
        )
        return dataclasses.replace(base, **over)

    def prepare(self, cmd: OrderCommand | ManagementCommand, **over: Any) -> BrokerRequest:
        return prepare_request(cmd, self.readings(**over), LIMITS)

    def hold(self, side: Side = BUY, volume: str = "0.03", stop: str | None = None, target: str | None = None) -> int:
        stop = stop or ("1.07500" if side is BUY else "1.08500")
        return self.broker.inject_position(
            FX, side, D(volume), stop_loss=D(stop), take_profit=D(target) if target else None, magic=MAGIC
        )


@pytest.fixture
def bench() -> Bench:
    return Bench()


def entry(side: Side = BUY, **over: Any) -> OrderCommand:
    base: dict[str, Any] = dict(
        created_at=START,
        expires_at=START + timedelta(seconds=30),
        expected_login=LOGIN,
        expected_server=SERVER,
        symbol=FX,
        side=side,
        stop_loss=D("1.07500") if side is BUY else D("1.08500"),
        take_profit=D("1.09000") if side is BUY else D("1.07000"),
        max_deviation_points=17,
        magic=MAGIC,
    )
    return command(**{**base, **over})


def pending(side: Side, kind: OrderType, price: str, **over: Any) -> OrderCommand:
    base: dict[str, Any] = dict(order_type=kind, price=D(price), pending_expires_at=START + timedelta(hours=3))
    return entry(side, **{**base, **over})


def managing(action: ManagementAction, ticket: int, **over: Any) -> ManagementCommand:
    base: dict[str, Any] = dict(
        created_at=START,
        expires_at=START + timedelta(seconds=30),
        expected_login=LOGIN,
        expected_server=SERVER,
        symbol=FX,
        action=action,
        position_ticket=ticket,
        position_volume_lots=D("0.03"),
        current_stop_loss=D("1.07500"),
        new_stop_loss=D("1.07700") if action is ManagementAction.MOVE_STOP else None,
        close_volume_lots=D("0.01") if action is ManagementAction.PARTIAL_CLOSE else None,
        max_deviation_points=17,
        magic=MAGIC,
    )
    return management(**{**base, **over})


def cancelling(ticket: int, **over: Any) -> ManagementCommand:
    return managing(
        ManagementAction.CANCEL_PENDING,
        ticket,
        **{
            "position_ticket": None,
            "order_ticket": ticket,
            "position_side": None,
            "position_volume_lots": None,
            "current_stop_loss": None,
            **over,
        },
    )


def code(call: Callable[[], object]) -> str:
    with pytest.raises(PreparationRefusedError) as refused:
        call()
    return refused.value.code


def sent(bench: Bench, request: BrokerRequest) -> None:
    assert bench.broker.check(request).ok
    assert bench.broker.send(request).executed


# --- entrées --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("side", "order_type", "price"), [(BUY, BrokerOrderType.BUY, "1.08010"), (SELL, BrokerOrderType.SELL, "1.08000")]
)
def test_a_market_entry_carries_what_was_signed(
    bench: Bench, side: Side, order_type: BrokerOrderType, price: str
) -> None:
    cmd = entry(side)
    request = bench.prepare(cmd)
    assert request == BrokerRequest(
        action=TradeAction.DEAL,
        symbol=FX,
        order_type=order_type,
        volume=cmd.volume_lots,
        price=D(price),
        stop_loss=cmd.stop_loss,
        take_profit=cmd.take_profit,
        deviation_points=17,
        magic=MAGIC,
        comment=cmd.comment,
        filling=FillingPolicy.FOK,
    )
    sent(bench, request)
    (held,) = bench.broker.positions()
    assert (held.stop_loss, held.volume, held.comment) == (cmd.stop_loss, cmd.volume_lots, cmd.comment)


def test_preparing_sends_nothing(bench: Bench) -> None:
    bench.prepare(entry())
    assert bench.broker.positions() == () and bench.broker.open_orders() == ()


@pytest.mark.parametrize(("flags", "filling"), [(1, FillingPolicy.FOK), (2, FillingPolicy.IOC), (3, FillingPolicy.FOK)])
def test_the_filling_mode_is_one_the_symbol_announces(flags: int, filling: FillingPolicy) -> None:
    bench = Bench(filling_flags_raw=flags)
    request = bench.prepare(entry())
    assert request.filling is filling
    sent(bench, request)


@pytest.mark.parametrize("flags", [0, 4])
def test_no_known_filling_mode_is_a_refusal(flags: int) -> None:
    bench = Bench(filling_flags_raw=flags)
    ticket = bench.hold()
    assert code(lambda: bench.prepare(entry())) == "FILLING_UNAVAILABLE"
    assert code(lambda: bench.prepare(managing(ManagementAction.CLOSE, ticket))) == "FILLING_UNAVAILABLE"


@pytest.mark.parametrize(
    ("volume", "expected"),
    [("0.015", "VOLUME_OFF_STEP"), ("0.01", "VOLUME_OUT_OF_RANGE"), ("6", "VOLUME_OUT_OF_RANGE")],
)
def test_a_signed_volume_is_never_adjusted(volume: str, expected: str) -> None:
    bench = Bench(volume_min=D("0.02"), volume_max=D("5"))
    assert code(lambda: bench.prepare(entry(volume_lots=D(volume)))) == expected


@pytest.mark.parametrize(
    ("mode", "side", "allowed"), [(4, BUY, 1), (1, BUY, 1), (1, SELL, 0), (2, BUY, 0), (2, SELL, 1)]
)
def test_an_entry_respects_the_trading_mode_of_the_symbol(mode: int, side: Side, allowed: int) -> None:
    bench = Bench(trade_mode=mode)
    if allowed:
        sent(bench, bench.prepare(entry(side)))
        return
    assert code(lambda: bench.prepare(entry(side))) == "ENTRY_NOT_ALLOWED"


@pytest.mark.parametrize("mode", [0, 3])
def test_a_symbol_closed_to_entries_refuses_them(mode: int) -> None:
    assert code(lambda: Bench(trade_mode=mode).prepare(entry())) == "ENTRY_NOT_ALLOWED"


# --- stop : jamais plus large ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("side", "signed", "rounded"),
    [
        (BUY, "1.07501", "1.07505"),
        (BUY, "1.07505", "1.07505"),
        (SELL, "1.08499", "1.08495"),
        (SELL, "1.08495", "1.08495"),
    ],
)
def test_a_stop_between_two_steps_moves_closer(bench: Bench, side: Side, signed: str, rounded: str) -> None:
    request = bench.prepare(entry(side, stop_loss=D(signed)))
    assert request.stop_loss == D(rounded)
    sent(bench, request)


@pytest.mark.parametrize(("side", "signed", "rounded"), [(BUY, "1.09003", "1.09000"), (SELL, "1.06997", "1.07000")])
def test_a_target_between_two_steps_moves_closer(bench: Bench, side: Side, signed: str, rounded: str) -> None:
    assert bench.prepare(entry(side, take_profit=D(signed))).take_profit == D(rounded)


@given(
    side=st.sampled_from(Side),
    stop=st.decimals("1.07000", "1.07900", places=7),
    grid=st.sampled_from([D("0.00001"), GRID, D("0.00025"), D("0.0001")]),
)
def test_no_rounding_ever_widens_a_stop(side: Side, stop: Decimal, grid: Decimal) -> None:
    bench = Bench(tick_size=grid, stops_level_points=1)
    signed = stop if side is BUY else D("2.16") - stop
    target = None
    request = bench.prepare(entry(side, stop_loss=signed, take_profit=target))
    assert request.stop_loss is not None and request.stop_loss % grid == 0
    assert request.stop_loss >= signed if side is BUY else request.stop_loss <= signed
    assert abs(request.stop_loss - signed) < grid


def test_a_stop_that_rounding_brings_too_close_is_refused() -> None:
    bench = Bench(tick_size=D("0.001"), digits=5)
    # 1,07905 est signé à 95 points du prix de vente ; le pas suivant, 1,080, le touche
    assert code(lambda: bench.prepare(entry(stop_loss=D("1.07905")))) == "STOP_TOO_CLOSE"


@pytest.mark.parametrize(("side", "stop"), [(BUY, "1.07995"), (BUY, "1.08100"), (SELL, "1.08015"), (SELL, "1.07900")])
def test_a_stop_too_close_or_on_the_wrong_side_is_refused(bench: Bench, side: Side, stop: str) -> None:
    assert code(lambda: bench.prepare(entry(side, stop_loss=D(stop), take_profit=None))) == "STOP_TOO_CLOSE"


@pytest.mark.parametrize(("side", "target"), [(BUY, "1.08005"), (SELL, "1.08005")])
def test_a_target_too_close_is_refused(bench: Bench, side: Side, target: str) -> None:
    assert code(lambda: bench.prepare(entry(side, take_profit=D(target)))) == "TARGET_TOO_CLOSE"


def test_without_an_announced_distance_the_spread_is_the_minimum() -> None:
    bench = Bench(stops_level_points=0)
    assert code(lambda: bench.prepare(entry(stop_loss=D("1.07995")))) == "STOP_TOO_CLOSE"  # H-XM-LIM-STOPS-ZERO
    sent(bench, bench.prepare(entry(stop_loss=D("1.07990"))))


def test_a_price_step_that_the_digits_cannot_write_is_refused() -> None:
    bench = Bench(tick_size=D("0.0000025"))
    assert code(lambda: bench.prepare(entry(stop_loss=D("1.0750013")))) == "SPEC_INCOHERENT"


# --- ordres en attente ----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("side", "kind", "price", "order_type"),
    [
        (BUY, OrderType.LIMIT, "1.07900", BrokerOrderType.BUY_LIMIT),
        (BUY, OrderType.STOP, "1.08100", BrokerOrderType.BUY_STOP),
        (SELL, OrderType.LIMIT, "1.08100", BrokerOrderType.SELL_LIMIT),
        (SELL, OrderType.STOP, "1.07900", BrokerOrderType.SELL_STOP),
    ],
)
def test_a_pending_order_carries_its_price_and_its_server_expiry(
    bench: Bench, side: Side, kind: OrderType, price: str, order_type: BrokerOrderType
) -> None:
    cmd = pending(side, kind, price)
    request = bench.prepare(cmd)
    assert (request.action, request.order_type, request.price) == (TradeAction.PENDING, order_type, D(price))
    assert (request.filling, request.time_policy) == (FillingPolicy.RETURN, TimePolicy.SPECIFIED)
    assert cmd.pending_expires_at is not None
    assert request.expiration == int(cmd.pending_expires_at.timestamp()) + OFFSET_SECONDS
    sent(bench, request)


def test_a_symbol_without_precise_expiry_leaves_the_cancellation_to_the_system() -> None:
    bench = Bench(expiration_flags_raw=1)
    request = bench.prepare(pending(BUY, OrderType.LIMIT, "1.07900"))
    assert (request.time_policy, request.expiration) == (TimePolicy.GTC, None)
    sent(bench, request)


def test_a_symbol_with_neither_expiry_refuses() -> None:
    bench = Bench(expiration_flags_raw=2)
    assert code(lambda: bench.prepare(pending(BUY, OrderType.LIMIT, "1.07900"))) == "EXPIRY_UNAVAILABLE"


def test_an_entry_price_between_two_steps_is_refused_not_moved(bench: Bench) -> None:
    assert code(lambda: bench.prepare(pending(BUY, OrderType.LIMIT, "1.07903"))) == "PRICE_OFF_GRID"


@pytest.mark.parametrize(
    ("side", "kind", "price"),
    [
        (BUY, OrderType.LIMIT, "1.08100"),
        (BUY, OrderType.STOP, "1.07900"),
        (SELL, OrderType.LIMIT, "1.07900"),
        (SELL, OrderType.STOP, "1.08100"),
        (BUY, OrderType.LIMIT, "1.08005"),  # du bon côté, mais sous la distance minimale
    ],
)
def test_a_pending_price_already_passed_or_too_close_is_refused(
    bench: Bench, side: Side, kind: OrderType, price: str
) -> None:
    assert code(lambda: bench.prepare(pending(side, kind, price))) == "PRICE_TOO_CLOSE"


def test_the_stop_of_a_pending_order_is_measured_from_its_own_price(bench: Bench) -> None:
    far = pending(SELL, OrderType.LIMIT, "1.09000", stop_loss=D("1.09100"), take_profit=None)
    sent(bench, bench.prepare(far))
    near = pending(SELL, OrderType.LIMIT, "1.09000", stop_loss=D("1.09005"), take_profit=None)
    assert code(lambda: bench.prepare(near)) == "STOP_TOO_CLOSE"


# --- sorties --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("side", "order_type", "price"), [(BUY, BrokerOrderType.SELL, "1.08000"), (SELL, BrokerOrderType.BUY, "1.08010")]
)
@pytest.mark.parametrize("action", [ManagementAction.CLOSE, ManagementAction.PARTIAL_CLOSE])
def test_a_close_names_its_position_and_goes_the_other_way(
    bench: Bench, side: Side, order_type: BrokerOrderType, price: str, action: ManagementAction
) -> None:
    ticket = bench.hold(side)
    request = bench.prepare(managing(action, ticket, position_side=side, current_stop_loss=None))
    expected = D("0.03") if action is ManagementAction.CLOSE else D("0.01")
    assert (request.action, request.position_ticket) == (TradeAction.DEAL, ticket)
    assert (request.order_type, request.price, request.volume) == (order_type, D(price), expected)
    assert (request.stop_loss, request.take_profit, request.deviation_points) == (None, None, 17)
    sent(bench, request)
    assert sum(p.volume for p in bench.broker.positions()) == D("0.03") - expected


@pytest.mark.parametrize("mode", [1, 2, 3])
def test_a_symbol_closed_to_entries_still_prepares_a_close(mode: int) -> None:
    bench = Bench(trade_mode=mode)
    sent(bench, bench.prepare(managing(ManagementAction.CLOSE, bench.hold())))


def test_a_close_does_not_care_about_a_changed_stop(bench: Bench) -> None:
    ticket = bench.hold(stop="1.07600")
    assert bench.prepare(managing(ManagementAction.CLOSE, ticket, current_stop_loss=D("1.07500"))).volume == D("0.03")


@pytest.mark.parametrize("action", [ManagementAction.CLOSE, ManagementAction.PARTIAL_CLOSE, ManagementAction.MOVE_STOP])
@pytest.mark.parametrize(
    ("over", "expected"),
    [
        ({"position_ticket": 424242}, "POSITION_NOT_FOUND"),
        ({"position_volume_lots": Decimal("0.02")}, "POSITION_CHANGED"),
        ({"position_side": SELL, "current_stop_loss": None}, "POSITION_CHANGED"),
    ],
)
def test_a_position_that_differs_from_the_signed_one_is_refused(
    bench: Bench, action: ManagementAction, over: dict[str, Any], expected: str
) -> None:
    ticket = bench.hold()
    if action is ManagementAction.MOVE_STOP and "position_side" in over:
        over = {"position_side": SELL, "current_stop_loss": D("1.08500"), "new_stop_loss": D("1.08300")}
    assert code(lambda: bench.prepare(managing(action, ticket, **over))) == expected


@pytest.mark.parametrize(
    ("held", "closed", "symbol", "expected"),
    [
        ("0.03", "0.015", {}, "VOLUME_OFF_STEP"),
        ("0.03", "0.01", {"volume_min": Decimal("0.02")}, "VOLUME_OUT_OF_RANGE"),
        ("0.03", "0.02", {"volume_min": Decimal("0.02")}, "VOLUME_OUT_OF_RANGE"),  # le reste serait sous le minimum
    ],
)
def test_a_partial_close_leaves_two_valid_volumes(
    held: str, closed: str, symbol: dict[str, Any], expected: str
) -> None:
    bench = Bench(**symbol)
    cmd = managing(ManagementAction.PARTIAL_CLOSE, bench.hold(volume=held), close_volume_lots=D(closed))
    assert code(lambda: bench.prepare(cmd)) == expected


@pytest.mark.parametrize(
    ("side", "current", "signed", "rounded"),
    [(BUY, "1.07500", "1.07701", "1.07705"), (SELL, "1.08500", "1.08299", "1.08295")],
)
def test_a_moved_stop_keeps_the_target_of_the_position(
    bench: Bench, side: Side, current: str, signed: str, rounded: str
) -> None:
    target = "1.09000" if side is BUY else "1.07000"
    ticket = bench.hold(side, target=target)
    cmd = managing(
        ManagementAction.MOVE_STOP,
        ticket,
        position_side=side,
        current_stop_loss=D(current),
        new_stop_loss=D(signed),
    )
    request = bench.prepare(cmd)
    assert (request.action, request.position_ticket) == (TradeAction.SLTP, ticket)
    assert (request.stop_loss, request.take_profit) == (D(rounded), D(target))
    assert (request.order_type, request.volume, request.price) == (None, None, None)
    sent(bench, request)
    assert bench.broker.positions()[0].take_profit == D(target)


def test_a_stop_moved_by_someone_else_is_not_overwritten(bench: Bench) -> None:
    ticket = bench.hold(stop="1.07600")
    assert code(lambda: bench.prepare(managing(ManagementAction.MOVE_STOP, ticket))) == "POSITION_CHANGED"


def test_a_position_without_stop_is_not_a_stop_to_move(bench: Bench) -> None:
    ticket = bench.broker.inject_position(FX, BUY, D("0.03"), magic=MAGIC)
    assert code(lambda: bench.prepare(managing(ManagementAction.MOVE_STOP, ticket))) == "POSITION_CHANGED"


def test_a_new_stop_too_close_to_the_price_is_refused(bench: Bench) -> None:
    cmd = managing(ManagementAction.MOVE_STOP, bench.hold(), new_stop_loss=D("1.07995"))
    assert code(lambda: bench.prepare(cmd)) == "STOP_TOO_CLOSE"


def test_a_cancellation_names_its_order_and_needs_no_price(bench: Bench) -> None:
    sent(bench, bench.prepare(pending(BUY, OrderType.LIMIT, "1.07900")))
    (order,) = bench.broker.open_orders()
    request = bench.prepare(cancelling(order.ticket), tick=None, spec=None, positions=None)
    assert (request.action, request.order_ticket, request.symbol) == (TradeAction.REMOVE, order.ticket, FX)
    sent(bench, request)
    assert bench.broker.open_orders() == ()


def test_an_order_already_gone_or_on_another_symbol_is_not_cancelled(bench: Bench) -> None:
    assert code(lambda: bench.prepare(cancelling(777))) == "ORDER_NOT_FOUND"
    sent(bench, bench.prepare(pending(BUY, OrderType.LIMIT, "1.07900")))
    (order,) = bench.broker.open_orders()
    other = dataclasses.replace(order, symbol="OTHER")
    done = dataclasses.replace(order, state=OrderState.CANCELED)
    for orders in ((other,), (done,)):
        cancel = partial(bench.prepare, cancelling(order.ticket), orders=orders)
        assert code(cancel) == "ORDER_NOT_FOUND"


def test_the_same_ticket_on_another_symbol_is_not_the_position(bench: Bench) -> None:
    ticket = bench.hold()
    other = (dataclasses.replace(bench.broker.positions()[0], symbol="OTHER"),)
    cmd = managing(ManagementAction.CLOSE, ticket)
    assert code(lambda: bench.prepare(cmd, positions=other)) == "POSITION_NOT_FOUND"


def test_an_emergency_close_is_prepared_like_any_other(bench: Bench) -> None:
    cmd = managing(
        ManagementAction.CLOSE,
        bench.hold(),
        reason=ManagementReason.MISSING_STOP,
        management_intent_id=None,
        risk_decision_id=None,
        compliance_decision_id=None,
        current_stop_loss=None,
    )
    sent(bench, bench.prepare(cmd))


# --- lectures absentes, périmées ou étrangères ----------------------------------------------------------------------

Change = Callable[[Readings], Readings]


def _spec(**over: Any) -> Change:
    return lambda r: dataclasses.replace(r, spec=r.spec and r.spec.model_copy(update=over))


def _tick(**over: Any) -> Change:
    return lambda r: dataclasses.replace(r, tick=r.tick and r.tick.model_copy(update=over))


def _aged(what: str, seconds: int) -> Change:
    at: datetime = START - timedelta(seconds=seconds)
    return _spec(captured_at=at) if what == "spec" else _tick(time_utc=at)


def _read(seconds: int) -> Change:
    return lambda r: dataclasses.replace(r, read_at=START - timedelta(seconds=seconds))


def _session(**over: Any) -> Change:
    return lambda r: dataclasses.replace(r, **over)


BAD: list[tuple[Change, str]] = [
    (lambda r: dataclasses.replace(r, spec=None), "SPEC_MISSING"),
    (lambda r: dataclasses.replace(r, tick=None), "PRICE_MISSING"),
    (_aged("spec", 61), "SPEC_STALE"),
    (_aged("spec", -3), "SPEC_STALE"),
    (_read(4), "READ_STALE"),
    (_read(-3), "READ_STALE"),
    (_session(account_ref="xm-demo-b"), "SESSION_FOREIGN"),
    (_session(login=LOGIN + 1), "SESSION_FOREIGN"),
    (_session(server="Other-Demo"), "SESSION_FOREIGN"),
    (_spec(symbol="OTHER"), "SPEC_FOREIGN"),
    (_spec(account_ref="xm-demo-b"), "SPEC_FOREIGN"),
    (_spec(server="Other-Demo"), "SPEC_FOREIGN"),
    (_tick(symbol="OTHER"), "PRICE_FOREIGN"),
    (_tick(account_ref="xm-demo-b"), "PRICE_FOREIGN"),
    (_spec(data_origin=DataOrigin.EXTERNAL_HISTORICAL), "NOT_SIMULATED"),
    (_tick(data_origin=DataOrigin.EXTERNAL_HISTORICAL), "NOT_SIMULATED"),
    (lambda r: dataclasses.replace(r, data_origin=DataOrigin.EXTERNAL_HISTORICAL), "NOT_SIMULATED"),
]


@pytest.mark.parametrize(("change", "expected"), BAD)
@pytest.mark.parametrize("make", ["entry", "pending", "close", "partial", "stop"])
def test_a_missing_stale_or_foreign_reading_refuses(bench: Bench, make: str, change: Change, expected: str) -> None:
    ticket = bench.hold()
    makers: dict[str, Callable[[], OrderCommand | ManagementCommand]] = {
        "entry": entry,
        "pending": lambda: pending(BUY, OrderType.LIMIT, "1.07900"),
        "close": lambda: managing(ManagementAction.CLOSE, ticket),
        "partial": lambda: managing(ManagementAction.PARTIAL_CLOSE, ticket),
        "stop": lambda: managing(ManagementAction.MOVE_STOP, ticket),
    }
    cmd = makers[make]()
    good = bench.readings()
    prepare_request(cmd, good, LIMITS)
    assert code(lambda: prepare_request(cmd, change(good), LIMITS)) == expected


@pytest.mark.parametrize(
    ("what", "seconds"), [("spec", 60), ("spec", -2), ("tick", 5), ("tick", -2), ("read", 3), ("read", -2)]
)
def test_a_reading_at_the_limit_is_accepted(bench: Bench, what: str, seconds: int) -> None:
    change = _read(seconds) if what == "read" else _aged(what, seconds)
    assert prepare_request(entry(), change(bench.readings()), LIMITS)


# --- marché calme : la lecture est récente, la cotation ne l'est pas ------------------------------------------------


@pytest.mark.parametrize("seconds", [6, 3600, -3])
def test_an_entry_needs_a_recent_quote(bench: Bench, seconds: int) -> None:
    old = _aged("tick", seconds)(bench.readings())
    for cmd in (entry(), pending(BUY, OrderType.LIMIT, "1.07900")):
        assert code(partial(prepare_request, cmd, old, LIMITS)) == "QUOTE_STALE"


@pytest.mark.parametrize("seconds", [6, 3600])
@pytest.mark.parametrize("action", [ManagementAction.CLOSE, ManagementAction.PARTIAL_CLOSE, ManagementAction.MOVE_STOP])
def test_a_quiet_market_holds_back_neither_a_close_nor_a_tighter_stop(
    bench: Bench, action: ManagementAction, seconds: int
) -> None:
    ticket = bench.hold()
    quiet = _aged("tick", seconds)(bench.readings())
    sent(bench, prepare_request(managing(action, ticket), quiet, LIMITS))


def test_a_quiet_market_still_refuses_a_stop_too_close(bench: Bench) -> None:
    cmd = managing(ManagementAction.MOVE_STOP, bench.hold(), new_stop_loss=D("1.07995"))
    quiet = _aged("tick", 3600)(bench.readings())
    assert code(lambda: prepare_request(cmd, quiet, LIMITS)) == "STOP_TOO_CLOSE"


# --- annulation : elle aussi vérifie le compte et l'âge de la lecture -----------------------------------------------


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        (_read(4), "READ_STALE"),
        (_read(-3), "READ_STALE"),
        (_session(account_ref="xm-demo-b"), "SESSION_FOREIGN"),
        (_session(login=LOGIN + 1), "SESSION_FOREIGN"),
        (_session(server="Other-Demo"), "SESSION_FOREIGN"),
    ],
)
def test_a_cancellation_checks_the_account_and_the_age_of_the_read(bench: Bench, change: Change, expected: str) -> None:
    sent(bench, bench.prepare(pending(BUY, OrderType.LIMIT, "1.07900")))
    (order,) = bench.broker.open_orders()
    cmd = cancelling(order.ticket)
    assert code(lambda: prepare_request(cmd, change(bench.readings()), LIMITS)) == expected


# --- une entrée qu'on ne saurait pas fermer -------------------------------------------------------------------------


@pytest.mark.parametrize("flags", [0, 4])
def test_a_pending_order_that_could_not_be_closed_is_refused(flags: int) -> None:
    bench = Bench(filling_flags_raw=flags)
    assert code(lambda: bench.prepare(pending(BUY, OrderType.LIMIT, "1.07900"))) == "FILLING_UNAVAILABLE"


def test_unread_positions_or_orders_are_not_an_empty_list(bench: Bench) -> None:
    ticket = bench.hold()
    assert code(lambda: bench.prepare(managing(ManagementAction.CLOSE, ticket), positions=None)) == "POSITIONS_UNREAD"
    assert code(lambda: bench.prepare(cancelling(5), orders=None)) == "ORDERS_UNREAD"


def test_even_a_cancellation_is_refused_outside_simulation(bench: Bench) -> None:
    sent(bench, bench.prepare(pending(BUY, OrderType.LIMIT, "1.07900")))
    (order,) = bench.broker.open_orders()
    assert (
        code(lambda: bench.prepare(cancelling(order.ticket), data_origin=DataOrigin.EXTERNAL_HISTORICAL))
        == "NOT_SIMULATED"
    )


def test_the_refusal_names_no_account(bench: Bench) -> None:
    with pytest.raises(PreparationRefusedError) as refused:
        bench.prepare(entry(), spec=None)
    assert ACCOUNT not in str(refused.value) and SERVER not in str(refused.value)
    assert "SPEC_MISSING" in str(refused.value)


@pytest.mark.parametrize(
    "over",
    [
        {"read_max_age_seconds": 0},
        {"read_max_age_seconds": 31},
        {"quote_max_age_seconds": 0},
        {"quote_max_age_seconds": 61},
        {"spec_max_age_seconds": 0},
        {"spec_max_age_seconds": 86_401},
        {"clock_skew_seconds": -1},
        {"clock_skew_seconds": 11},
    ],
)
def test_the_limits_are_bounded_and_have_no_default(over: dict[str, int]) -> None:
    with pytest.raises(ValueError):
        dataclasses.replace(LIMITS, **over)
    assert all(field.default is dataclasses.MISSING for field in dataclasses.fields(PreparationLimits))


def test_the_module_knows_neither_the_official_adapter_nor_any_way_to_send() -> None:
    tree = ast.parse(Path(inspect.getfile(prepare_request)).read_text(encoding="utf-8"))
    imported = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert imported <= {"__future__", "dataclasses", "datetime", "decimal", "typing"} | {
        name for name in imported if name.startswith("traderia.core")
    }
    assert not any(isinstance(n, ast.Import) for n in ast.walk(tree))
    called = {n.func.attr for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)}
    assert called.isdisjoint({"send", "check", "order_send", "order_check"})
