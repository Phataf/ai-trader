"""Second close of a position whose previous close has an unknown outcome (risk B of the two-risk note).

What these tests prove, on ``FakeBroker`` only:

- a close is prepared on the position read just before: the signed ticket, side and volume must match it
  (``POSITION_NOT_FOUND``, ``POSITION_CHANGED``), and the request is a ``DEAL`` of the opposite side, by ticket, never
  above the volume read;
- when the previous close executes late, after the second one was prepared, the server refuses the second one (closed
  position, or volume above what remains): no opposite position is ever opened.

The second point is a property of a hedging account (positions closed by ticket), the only margin mode allowed
(``ALLOWED_MARGIN_MODES``). That XM behaves the same is hypothesis H-XM-CLOSE-BY-TICKET (``docs/runbook/xm-facts.md``),
to be checked on a demo account at the transactional stage: nothing here proves it.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from tests.factories import management
from tests.fake_broker_support import FX, LOGIN, MAGIC, SERVER, START, fx_symbol, make_broker, quote
from traderia.core.contracts import DataOrigin, ManagementCommand, Side, Tick, TradingMode
from traderia.core.contracts.enums import ManagementAction
from traderia.core.ports import (
    BrokerOutcomeUnknownError,
    BrokerPosition,
    BrokerRequest,
    FixedClock,
    TradeAction,
    TradeRetcode,
)
from traderia.mt5 import translate
from traderia.mt5.fake_broker import FakeBroker, LoseResponse
from traderia.mt5.prepare import PreparationLimits, PreparationRefusedError, Readings, prepare_request

pytestmark = pytest.mark.unit

ACCOUNT = "xm-demo-a"
LIMITS = PreparationLimits(
    read_max_age_seconds=3, quote_max_age_seconds=5, spec_max_age_seconds=60, clock_skew_seconds=2
)
STEP = Decimal("0.01")
HELD = Decimal("0.05")
CLOSE, PARTIAL = ManagementAction.CLOSE, ManagementAction.PARTIAL_CLOSE


class Bench:
    """Fake broker with one position held by the system; readings taken as the gateway will take them."""

    def __init__(self, side: Side = Side.BUY, volume: Decimal = HELD) -> None:
        self.clock = FixedClock(START)
        self.broker: FakeBroker = make_broker(self.clock, symbols=(fx_symbol(),))
        quote(self.broker, "1.08000", "1.08010")
        self.side = side
        stop = Decimal("1.07500") if side is Side.BUY else Decimal("1.08500")
        self.ticket = self.broker.inject_position(FX, side, volume, stop_loss=stop, magic=MAGIC)

    def readings(self) -> Readings:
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
        return Readings(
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

    def held(self) -> Decimal:
        """Volume of the system position, as read now; zero once it is gone."""
        return sum((p.volume for p in self.broker.positions() if p.ticket == self.ticket), Decimal(0))

    def signed(self, action: ManagementAction, *, volume: Decimal, part: Decimal | None = None) -> ManagementCommand:
        """A close signed on a position of ``volume`` lots, as the control service signs it after its own read."""
        over: dict[str, Any] = dict(
            created_at=START,
            expires_at=START + timedelta(seconds=30),
            expected_login=LOGIN,
            expected_server=SERVER,
            symbol=FX,
            action=action,
            position_ticket=self.ticket,
            position_side=self.side,
            position_volume_lots=volume,
            current_stop_loss=None,
            new_stop_loss=None,
            close_volume_lots=part,
            max_deviation_points=17,
            magic=MAGIC,
        )
        return management(**over)

    def prepare(self, command: ManagementCommand, readings: Readings | None = None) -> BrokerRequest:
        return prepare_request(command, readings or self.readings(), LIMITS)

    def opposite(self) -> tuple[BrokerPosition, ...]:
        return tuple(p for p in self.broker.positions() if p.side is not self.side)


def refusal(bench: Bench, command: ManagementCommand) -> str:
    with pytest.raises(PreparationRefusedError) as refused:
        bench.prepare(command)
    return refused.value.code


SIDES = pytest.mark.parametrize("side", [Side.BUY, Side.SELL])


@SIDES
def test_a_close_with_a_lost_answer_leaves_nothing_for_a_second_close(side: Side) -> None:
    bench = Bench(side)
    first = bench.prepare(bench.signed(CLOSE, volume=HELD))
    bench.broker.script_send(LoseResponse())
    with pytest.raises(BrokerOutcomeUnknownError):
        bench.broker.send(first)
    sends = bench.broker.send_count
    assert refusal(bench, bench.signed(CLOSE, volume=HELD)) == "POSITION_NOT_FOUND"
    assert bench.broker.send_count == sends  # nothing left for the broker
    assert bench.broker.positions() == ()


@SIDES
def test_a_partial_close_with_a_lost_answer_refuses_a_close_signed_on_the_old_volume(side: Side) -> None:
    bench = Bench(side)
    part = Decimal("0.02")
    first = bench.prepare(bench.signed(PARTIAL, volume=HELD, part=part))
    bench.broker.script_send(LoseResponse())
    with pytest.raises(BrokerOutcomeUnknownError):
        bench.broker.send(first)
    assert refusal(bench, bench.signed(CLOSE, volume=HELD)) == "POSITION_CHANGED"
    assert refusal(bench, bench.signed(PARTIAL, volume=HELD, part=part)) == "POSITION_CHANGED"
    rebuilt = bench.prepare(bench.signed(CLOSE, volume=HELD - part))  # built on the position read again
    assert rebuilt.volume == HELD - part
    assert bench.broker.send(rebuilt).executed
    assert bench.broker.positions() == ()


@SIDES
def test_a_full_close_that_executes_late_makes_the_server_refuse_the_second_one(side: Side) -> None:
    bench = Bench(side)
    readings = bench.readings()  # both closes see the position still open
    late = bench.prepare(bench.signed(CLOSE, volume=HELD), readings)
    second = bench.prepare(bench.signed(CLOSE, volume=HELD), readings)
    assert bench.broker.send(late).executed
    result = bench.broker.send(second)
    assert not result.executed
    assert result.known_retcode is TradeRetcode.POSITION_CLOSED
    assert bench.broker.positions() == ()


@SIDES
@pytest.mark.parametrize("part", [Decimal("0.01"), Decimal("0.02"), Decimal("0.04")])
def test_a_partial_close_that_executes_late_makes_the_server_refuse_a_close_of_the_old_volume(
    side: Side, part: Decimal
) -> None:
    bench = Bench(side)
    readings = bench.readings()
    late = bench.prepare(bench.signed(PARTIAL, volume=HELD, part=part), readings)
    second = bench.prepare(bench.signed(CLOSE, volume=HELD), readings)
    assert bench.broker.send(late).executed
    result = bench.broker.send(second)
    assert not result.executed
    assert result.known_retcode is TradeRetcode.INVALID_CLOSE_VOLUME
    assert bench.held() == HELD - part
    assert bench.opposite() == ()


@SIDES
def test_two_partial_closes_from_one_read_never_take_more_than_the_position(side: Side) -> None:
    bench = Bench(side)
    readings = bench.readings()
    first = bench.prepare(bench.signed(PARTIAL, volume=HELD, part=Decimal("0.03")), readings)
    second = bench.prepare(bench.signed(PARTIAL, volume=HELD, part=Decimal("0.03")), readings)
    assert bench.broker.send(first).executed
    result = bench.broker.send(second)
    assert not result.executed
    assert result.known_retcode is TradeRetcode.INVALID_CLOSE_VOLUME
    assert bench.held() == Decimal("0.02")
    assert bench.opposite() == ()


# --- property: any interleaving of reads, preparations and sends ----------------------------------------------------

_LOTS = st.integers(min_value=1, max_value=int(HELD / STEP))
_STEP = st.one_of(
    st.tuples(st.just("prepare_close"), st.just(0)),
    st.tuples(st.just("prepare_partial"), _LOTS),
    st.tuples(st.just("send"), st.integers(min_value=0, max_value=7)),
    st.tuples(st.just("lose"), st.integers(min_value=0, max_value=7)),
)


@given(side=st.sampled_from([Side.BUY, Side.SELL]), steps=st.lists(_STEP, max_size=14))
def test_no_interleaving_of_closes_opens_an_opposite_position_or_closes_more_than_was_held(
    side: Side, steps: list[tuple[str, int]]
) -> None:
    """Closes are prepared on the position read at that moment and sent in any order, some with a lost answer. The
    position never changes side, never grows from one step to the next, and no request ever names another ticket,
    the same side, or more than the volume read when it was prepared."""
    bench = Bench(side)
    prepared: list[BrokerRequest] = []
    for kind, value in steps:
        before = bench.held()
        if kind.startswith("prepare"):
            read = bench.held()
            if read == 0:
                continue
            if kind == "prepare_close":
                command = bench.signed(CLOSE, volume=read)
            else:
                part = value * STEP
                if part >= read:
                    continue
                command = bench.signed(PARTIAL, volume=read, part=part)
            try:
                request = bench.prepare(command)
            except PreparationRefusedError:
                continue
            assert (request.action, request.position_ticket, request.symbol) == (TradeAction.DEAL, bench.ticket, FX)
            assert request.order_type is not None and request.order_type.side is not side
            assert request.volume is not None and request.volume <= read
            prepared.append(request)
        elif prepared:
            request = prepared.pop(value % len(prepared))
            if kind == "lose":
                bench.broker.script_send(LoseResponse())  # executed then answer lost, unless the server refuses it
            try:
                bench.broker.send(request)
            except BrokerOutcomeUnknownError:
                assert kind == "lose"
        assert bench.opposite() == ()
        assert 0 <= bench.held() <= before  # the exposure after a close is never greater than before
        assert all(p.ticket == bench.ticket for p in bench.broker.positions())


def test_the_bench_reads_what_a_lost_answer_executed() -> None:
    """Guard for the tests above: a lost answer does execute on this fake broker (``LoseResponse``)."""
    bench = Bench()
    request = bench.prepare(bench.signed(PARTIAL, volume=HELD, part=Decimal("0.01")))
    bench.broker.script_send(LoseResponse())
    with pytest.raises(BrokerOutcomeUnknownError):
        bench.broker.send(request)
    assert bench.held() == HELD - Decimal("0.01")
