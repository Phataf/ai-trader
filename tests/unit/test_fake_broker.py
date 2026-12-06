"""Faux terminal : session, marché, exécution, refus du serveur, ordres en attente, stops, swaps, stop-out."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from tests.fake_broker_support import (
    COMMENT,
    FX,
    GOLD,
    LOGIN,
    MAGIC,
    PASSWORD,
    SERVER,
    START,
    START_SERVER_S,
    account,
    close,
    fx_symbol,
    gold_symbol,
    make_broker,
    market,
    quote,
    weekday_sessions,
)
from traderia.core.contracts import AccountSnapshot, MarginMode, ReportedTradeMode, TradingMode
from traderia.core.contracts.account import MARGIN_MODE_BY_RAW, TRADE_MODE_BY_RAW
from traderia.core.contracts.enums import DataOrigin, Side
from traderia.core.ids import uuid7
from traderia.core.ports import (
    CHECK_OK,
    BrokerConnectionError,
    BrokerDisconnectedError,
    BrokerError,
    BrokerOrderType,
    BrokerRequest,
    BrokerSymbolError,
    DealEntryRaw,
    DealReasonRaw,
    DealTypeRaw,
    FillingPolicy,
    FixedClock,
    OrderState,
    SecretValue,
    TimePolicy,
    TradeAction,
    TradeRetcode,
)
from traderia.mt5.fake_broker import (
    FakeBroker,
    FakeBrokerConfigError,
    FakeSession,
    FakeSymbol,
    Slippage,
    read_tick_csv,
)

pytestmark = pytest.mark.unit

FIXTURE = Path(__file__).parents[1] / "fixtures" / "fake_broker" / "ticks_testfx.csv"
BUY, SELL = BrokerOrderType.BUY, BrokerOrderType.SELL


def _ready(clock: FixedClock | None = None, **kwargs: object) -> FakeBroker:
    broker = make_broker(clock, **kwargs)  # type: ignore[arg-type]
    quote(broker, "1.08000", "1.08010")
    return broker


def _pending(order_type: BrokerOrderType, price: str, **kwargs: object) -> BrokerRequest:
    volume = kwargs.pop("volume", Decimal("0.01"))
    return BrokerRequest(
        action=TradeAction.PENDING,
        symbol=FX,
        order_type=order_type,
        volume=volume,  # type: ignore[arg-type]
        price=Decimal(price),
        magic=MAGIC,
        comment=COMMENT,
        **kwargs,  # type: ignore[arg-type]
    )


# ------------------------------------------------------------------------------------------------------- session


def test_calls_before_connect_are_refused() -> None:
    broker = make_broker(connect=False)
    with pytest.raises(BrokerDisconnectedError):
        broker.account_info()
    with pytest.raises(BrokerConnectionError):
        broker.connect(LOGIN + 1, SERVER, PASSWORD)
    with pytest.raises(BrokerConnectionError):
        broker.connect(LOGIN, "Other-Server", PASSWORD)
    with pytest.raises(TypeError):
        broker.connect(LOGIN, SERVER, "plain-text")  # type: ignore[arg-type]
    broker.connect(LOGIN, SERVER, PASSWORD)
    assert broker.account_info().login == LOGIN
    broker.disconnect()
    with pytest.raises(BrokerDisconnectedError):
        broker.positions()


def test_password_is_never_kept() -> None:
    secret = SecretValue("another-fake-password")
    broker = make_broker(connect=False)
    broker.connect(LOGIN, SERVER, secret)
    assert all(v is not secret for v in vars(broker).values())
    assert "another-fake-password" not in repr(vars(broker))


def test_initial_account_and_terminal() -> None:
    broker = make_broker()
    info = broker.account_info()
    assert (info.balance, info.equity, info.margin, info.free_margin) == (
        Decimal(100),
        Decimal(100),
        Decimal(0),
        Decimal(100),
    )
    assert info.margin_level_pct is None
    assert (info.trade_mode_raw, info.margin_mode_raw) == (0, 2)
    terminal = broker.terminal_info()
    assert terminal.connected and terminal.trade_allowed


@pytest.mark.parametrize(
    ("trade_mode_raw", "margin_mode_raw", "expected"),
    [
        (0, 2, ()),
        (2, 2, ("ACCOUNT_MODE_MISMATCH", "REAL_TRADING_LOCKED")),
        (1, 2, ("ACCOUNT_CONTEST_REFUSED", "ACCOUNT_MODE_MISMATCH")),
        (0, 0, ("MARGIN_MODE_NOT_ALLOWED",)),
    ],
)
def test_reported_modes_feed_the_account_refusals(
    trade_mode_raw: int, margin_mode_raw: int, expected: tuple[str, ...]
) -> None:
    """Préparation de AC1-08 : le faux terminal rapporte un compte réel, de concours ou en compensation, et la
    photographie configurée en démo bloque tout ordre. La traduction complète est faite par le connecteur (1.4)."""
    broker = make_broker(account=account(trade_mode_raw=trade_mode_raw, margin_mode_raw=margin_mode_raw))
    info = broker.account_info()
    terminal = broker.terminal_info()
    snapshot = AccountSnapshot(
        snapshot_id=uuid7(),
        captured_at=START,
        server_time=START,
        account_ref="xm-demo-a",
        mode=TradingMode.DEMO,
        trade_mode_raw=info.trade_mode_raw,
        trade_mode_reported=TRADE_MODE_BY_RAW.get(info.trade_mode_raw, ReportedTradeMode.UNKNOWN),
        margin_mode_raw=info.margin_mode_raw,
        margin_mode=MARGIN_MODE_BY_RAW.get(info.margin_mode_raw, MarginMode.UNKNOWN),
        login=info.login,
        server=info.server,
        currency=info.currency,
        leverage=info.leverage,
        balance=info.balance,
        equity=info.equity,
        margin=info.margin,
        free_margin=info.free_margin,
        trade_allowed=info.trade_allowed,
        trade_expert=info.trade_expert,
        terminal_trade_allowed=terminal.trade_allowed,
        terminal_connected=terminal.connected,
        data_origin=DataOrigin.XM_DEMO,  # exigé par le contrat en mode DÉMO ; objet de test, jamais enregistré
    )
    assert snapshot.blocking_reasons == expected


# -------------------------------------------------------------------------------------------------------- marché


def test_symbols_and_server_time() -> None:
    clock = FixedClock(START)
    broker = make_broker(clock, symbols=(fx_symbol(), gold_symbol()))
    assert broker.symbol_names() == (FX, GOLD)
    assert broker.symbol_info(GOLD).digits == 2
    assert broker.server_time() == START_SERVER_S
    clock.advance(61)
    assert broker.server_time() == START_SERVER_S + 61
    with pytest.raises(BrokerSymbolError):
        broker.symbol_info("NOPE")
    with pytest.raises(BrokerError, match="aucun prix"):
        broker.last_tick(FX)


def test_last_tick_and_current_spread() -> None:
    broker = _ready()
    tick = broker.last_tick(FX)
    assert (tick.bid, tick.ask, tick.time_msc) == (Decimal("1.08000"), Decimal("1.08010"), START_SERVER_S * 1000)
    assert broker.symbol_info(FX).spread_points == 10
    quote(broker, "1.08000", "1.08025")
    assert broker.symbol_info(FX).spread_points == 25


def test_ticks_replayed_from_file_and_ranges() -> None:
    broker = make_broker()
    rows = read_tick_csv(FIXTURE)
    assert broker.replay(FX, rows) == 7
    first = rows[0][0]
    ticks = broker.ticks_range(FX, first, first + 60_100)
    assert len(ticks) == 3  # [début, fin) : le tick à +60,1 s exactement est exclu
    assert len(broker.ticks_range(FX, first, first + 60_101)) == 4
    assert ticks.bid[0] == Decimal("1.08000")
    assert ticks.time_msc == tuple(sorted(ticks.time_msc))
    bars = broker.bars_range(FX, "M1", first // 1000, first // 1000 + 180)
    assert bars.open_time == (first // 1000, first // 1000 + 60, first // 1000 + 120)
    assert (bars.open[0], bars.high[0], bars.low[0], bars.close[0]) == (
        Decimal("1.08000"),
        Decimal("1.08002"),
        Decimal("1.07995"),
        Decimal("1.07995"),
    )
    assert bars.tick_volume == (3, 3, 1)
    assert bars.spread_points[0] == 10
    assert bars.spread_points[1] == 8
    with pytest.raises(FakeBrokerConfigError, match="désordre"):
        broker.push_tick(FX, Decimal("1.1"), Decimal("1.1001"), time_msc=first)
    with pytest.raises(FakeBrokerConfigError, match="incohérent"):
        broker.push_tick(FX, Decimal("1.1"), Decimal("1.0"))


def test_margin_per_lot() -> None:
    broker = _ready()
    assert broker.calc_margin(BUY, FX, Decimal("0.05"), Decimal("1.08")) == Decimal("50.00")


# ----------------------------------------------------------------------------------------------- ordres au marché


def test_market_buy_opens_a_position_with_its_stop() -> None:
    broker = _ready(symbols=(fx_symbol(commission_per_lot=Decimal(7)),))
    result = broker.send(market(BUY, "0.02", sl="1.07900", tp="1.08200"))
    assert result.retcode == TradeRetcode.DONE and result.executed
    assert (result.price, result.volume) == (Decimal("1.08010"), Decimal("0.02"))
    (position,) = broker.positions(comment=COMMENT)
    assert position.ticket == result.order_ticket == position.identifier
    assert (position.side, position.stop_loss, position.take_profit) == (Side.BUY, Decimal("1.079"), Decimal("1.082"))
    assert position.profit == Decimal("-0.20")  # 10 points de spread, 0,02 lot
    (deal,) = broker.history_deals(START_SERVER_S, START_SERVER_S + 1, magic=MAGIC)
    assert (deal.entry_raw, deal.type_raw, deal.reason_raw) == (DealEntryRaw.IN, DealTypeRaw.BUY, DealReasonRaw.EXPERT)
    assert deal.commission == Decimal("-0.14")
    assert broker.account_info().balance == Decimal("99.86")
    (order,) = broker.history_orders(START_SERVER_S, START_SERVER_S + 1, comment=COMMENT)
    assert (order.state, order.position_ticket) == (OrderState.FILLED, position.ticket)
    assert broker.positions(magic=MAGIC + 1) == ()


def test_full_and_partial_close() -> None:
    broker = _ready()
    ticket = broker.send(market(SELL, "0.03", sl="1.08200")).order_ticket
    assert ticket is not None
    quote(broker, "1.07890", "1.07900")
    partial = broker.send(close(ticket, BUY, "0.01"))
    assert partial.retcode == TradeRetcode.DONE
    (position,) = broker.positions()
    assert position.volume == Decimal("0.02")
    final = broker.send(close(ticket, BUY, "0.02"))
    assert final.price == Decimal("1.07900")
    assert broker.positions() == ()
    outs = [d for d in broker.history_deals(0, 2**40, position_ticket=ticket) if d.entry_raw == DealEntryRaw.OUT]
    assert [d.profit for d in outs] == [Decimal("1.00"), Decimal("2.00")]  # (1.08000 - 1.07900) / 0.00001 x volume
    assert broker.account_info().balance == Decimal("103.00")


def test_comment_is_truncated_like_the_server() -> None:
    broker = _ready(comment_max_length=12)
    broker.send(market(BUY, comment="tia:ABCDEFGHIJKL-extra"))
    assert broker.positions()[0].comment == "tia:ABCDEFGH"


def test_instant_execution_requotes_beyond_the_deviation() -> None:
    broker = _ready(symbols=(fx_symbol(execution_mode_raw=1),))
    broker.script_send(Slippage(points=8))
    requested = market(BUY, price=Decimal("1.08010"), deviation_points=5)
    assert broker.send(requested).retcode == TradeRetcode.REQUOTE
    broker.script_send(Slippage(points=3))
    assert broker.send(requested).retcode == TradeRetcode.DONE


def test_check_reports_margin_without_executing() -> None:
    broker = _ready()
    ok = broker.check(market(BUY, "0.05", sl="1.07900"))
    assert ok.ok and ok.retcode == CHECK_OK
    assert (ok.margin, ok.margin_free_after) == (Decimal("50.00"), Decimal("50.00"))
    refused = broker.check(market(BUY, "0.2"))
    assert refused.retcode == TradeRetcode.NO_MONEY
    assert broker.positions() == () and broker.send_count == 0


# ------------------------------------------------------------------------------------------------ refus du serveur


@pytest.mark.parametrize(
    ("request_", "retcode"),
    [
        (market(BUY, "0.001"), TradeRetcode.INVALID_VOLUME),
        (market(BUY, "0.015"), TradeRetcode.INVALID_VOLUME),
        (market(BUY, "51"), TradeRetcode.INVALID_VOLUME),
        (market(BUY, filling=FillingPolicy.BOC), TradeRetcode.INVALID_FILL),
        (market(BUY, filling=FillingPolicy.RETURN), TradeRetcode.INVALID_FILL),
        (market(BUY, sl="1.08005"), TradeRetcode.INVALID_STOPS),  # stop au-dessus du bid d'un achat
        (market(BUY, sl="1.07995"), TradeRetcode.INVALID_STOPS),  # plus près que 10 points
        (market(BUY, tp="1.08005"), TradeRetcode.INVALID_STOPS),
        (market(SELL, sl="1.08000"), TradeRetcode.INVALID_STOPS),
        (market(SELL, tp="1.08015"), TradeRetcode.INVALID_STOPS),
        (market(BUY, "0.11"), TradeRetcode.NO_MONEY),
        (market(BUY, symbol="NOPE"), TradeRetcode.INVALID),
        (close(424242, SELL, "0.01"), TradeRetcode.POSITION_CLOSED),
    ],
)
def test_server_refusals_execute_nothing(request_: BrokerRequest, retcode: TradeRetcode) -> None:
    broker = _ready()
    result = broker.send(request_)
    assert result.retcode == retcode and not result.executed
    assert broker.positions() == () and broker.account_info().balance == Decimal(100)


def test_return_filling_follows_execution_mode_or_override() -> None:
    request = market(BUY, filling=FillingPolicy.RETURN)
    assert _ready(symbols=(fx_symbol(execution_mode_raw=1),)).send(request).retcode == TradeRetcode.DONE
    assert _ready(symbols=(fx_symbol(return_filling_allowed=True),)).send(request).retcode == TradeRetcode.DONE
    flags_ioc_only = _ready(symbols=(fx_symbol(filling_flags_raw=2),))
    assert flags_ioc_only.send(market(BUY)).retcode == TradeRetcode.INVALID_FILL
    assert flags_ioc_only.send(market(BUY, filling=FillingPolicy.IOC)).retcode == TradeRetcode.DONE


@pytest.mark.parametrize(
    ("trade_mode", "order_type", "retcode"),
    [
        (0, BUY, TradeRetcode.TRADE_DISABLED),
        (3, BUY, TradeRetcode.CLOSE_ONLY),
        (1, SELL, TradeRetcode.LONG_ONLY),
        (2, BUY, TradeRetcode.SHORT_ONLY),
        (1, BUY, TradeRetcode.DONE),
        (2, SELL, TradeRetcode.DONE),
    ],
)
def test_symbol_trade_modes(trade_mode: int, order_type: BrokerOrderType, retcode: TradeRetcode) -> None:
    broker = _ready(symbols=(fx_symbol(trade_mode=trade_mode),))
    assert broker.send(market(order_type)).retcode == retcode


def test_close_only_still_allows_closing() -> None:
    broker = _ready()
    ticket = broker.send(market(BUY)).order_ticket
    assert ticket is not None
    broker.set_symbol(fx_symbol(trade_mode=3))
    assert broker.send(close(ticket, SELL, "0.01")).retcode == TradeRetcode.DONE
    broker.set_symbol(fx_symbol(trade_mode=0))
    assert broker.send(market(BUY)).retcode == TradeRetcode.TRADE_DISABLED


def test_permissions_algo_trading_and_link() -> None:
    broker = _ready()
    broker.set_algo_trading(False)
    assert broker.terminal_info().trade_allowed is False
    assert broker.send(market(BUY)).retcode == TradeRetcode.CLIENT_DISABLES_AT
    broker.set_algo_trading(True)
    broker.set_account_permissions(trade_allowed=True, trade_expert=False)
    assert broker.send(market(BUY)).retcode == TradeRetcode.SERVER_DISABLES_AT
    broker.set_account_permissions(trade_allowed=False, trade_expert=True)
    assert broker.send(market(BUY)).retcode == TradeRetcode.TRADE_DISABLED
    assert broker.account_info().trade_allowed is False
    broker.set_account_permissions(trade_allowed=True, trade_expert=True)
    assert broker.send(market(BUY)).retcode == TradeRetcode.DONE


def test_no_price_and_order_limit() -> None:
    broker = make_broker(account=account(limit_orders=1))
    assert broker.send(market(BUY)).retcode == TradeRetcode.PRICE_OFF
    quote(broker, "1.08000", "1.08010")
    assert broker.send(market(BUY)).retcode == TradeRetcode.DONE
    assert broker.send(market(BUY)).retcode == TradeRetcode.LIMIT_ORDERS


def test_market_closed_on_weekend_and_outside_sessions() -> None:
    clock = FixedClock(START)
    broker = make_broker(clock, symbols=(fx_symbol(trade_sessions=weekday_sessions()),))
    quote(broker, "1.08000", "1.08010")
    assert broker.send(market(BUY)).retcode == TradeRetcode.DONE
    clock.advance(timedelta(days=5).total_seconds())  # samedi
    broker.sync()
    assert broker.send(market(BUY)).retcode == TradeRetcode.MARKET_CLOSED
    ticket = broker.positions()[0].ticket
    assert broker.send(close(ticket, SELL, "0.01")).retcode == TradeRetcode.MARKET_CLOSED
    clock.advance(timedelta(days=2).total_seconds() - 10 * 3600 + 60)  # lundi 00:01, avant l'ouverture
    assert broker.send(market(BUY)).retcode == TradeRetcode.MARKET_CLOSED
    clock.advance(5 * 60)
    assert broker.send(close(ticket, SELL, "0.01")).retcode == TradeRetcode.DONE


def test_closing_rules() -> None:
    broker = _ready()
    ticket = broker.send(market(BUY, "0.02")).order_ticket
    assert ticket is not None
    assert broker.send(close(ticket, BUY, "0.01")).retcode == TradeRetcode.INVALID  # même sens que la position
    assert broker.send(close(ticket, SELL, "0.03")).retcode == TradeRetcode.INVALID_CLOSE_VOLUME
    assert broker.send(close(ticket, SELL, "0.015")).retcode == TradeRetcode.INVALID_VOLUME
    assert broker.send(close(ticket, SELL, "0.01", filling=FillingPolicy.BOC)).retcode == TradeRetcode.INVALID_FILL
    assert broker.positions()[0].volume == Decimal("0.02")


# ----------------------------------------------------------------------------------------------- ordres en attente


def test_pending_orders_are_placed_validated_and_triggered() -> None:
    broker = _ready()
    assert broker.send(_pending(BrokerOrderType.BUY_LIMIT, "1.08005")).retcode == TradeRetcode.INVALID_PRICE
    assert broker.send(_pending(BrokerOrderType.BUY_STOP, "1.08015")).retcode == TradeRetcode.INVALID_PRICE
    assert broker.send(_pending(BrokerOrderType.SELL_LIMIT, "1.07990")).retcode == TradeRetcode.INVALID_PRICE
    assert broker.send(_pending(BrokerOrderType.SELL_STOP, "1.07995")).retcode == TradeRetcode.INVALID_PRICE
    bad_stop = _pending(BrokerOrderType.BUY_LIMIT, "1.07900", stop_loss=Decimal("1.07950"))
    assert broker.send(bad_stop).retcode == TradeRetcode.INVALID_STOPS
    placed = broker.send(_pending(BrokerOrderType.BUY_LIMIT, "1.07900", stop_loss=Decimal("1.07800")))
    assert placed.retcode == TradeRetcode.PLACED and placed.executed
    sell_stop = broker.send(_pending(BrokerOrderType.SELL_STOP, "1.07850", stop_loss=Decimal("1.08000")))
    assert len(broker.open_orders(comment=COMMENT)) == 2
    quote(broker, "1.07895", "1.07899")  # l'achat limite se déclenche
    (position,) = broker.positions()
    assert (position.ticket, position.open_price, position.stop_loss) == (
        placed.order_ticket,
        Decimal("1.07899"),
        Decimal("1.078"),
    )
    assert [o.ticket for o in broker.open_orders()] == [sell_stop.order_ticket]
    quote(broker, "1.07840", "1.07850")
    assert len(broker.positions()) == 2 and broker.open_orders() == ()


def test_pending_cancel_and_expiry() -> None:
    clock = FixedClock(START)
    broker = _ready(clock)
    unknown = BrokerRequest(action=TradeAction.REMOVE, symbol=FX, order_ticket=999)
    assert broker.send(unknown).retcode == TradeRetcode.INVALID_ORDER
    first = broker.send(_pending(BrokerOrderType.BUY_LIMIT, "1.07500")).order_ticket
    cancel = BrokerRequest(action=TradeAction.REMOVE, symbol=FX, order_ticket=first)
    assert broker.send(cancel).retcode == TradeRetcode.DONE
    timed = _pending(
        BrokerOrderType.BUY_LIMIT, "1.07500", time_policy=TimePolicy.SPECIFIED, expiration=START_SERVER_S + 60
    )
    second = broker.send(timed).order_ticket
    daily = broker.send(_pending(BrokerOrderType.SELL_LIMIT, "1.09000", time_policy=TimePolicy.DAY)).order_ticket
    assert first is not None and second is not None and daily is not None
    clock.advance(60)
    broker.sync()
    assert [o.ticket for o in broker.open_orders()] == [daily]
    clock.advance(timedelta(hours=14).total_seconds())  # minuit du serveur passé
    broker.sync()
    assert broker.open_orders() == ()
    states = {o.ticket: o.state for o in broker.history_orders(0, 2**40)}
    assert (states[first], states[second], states[daily]) == (
        OrderState.CANCELED,
        OrderState.EXPIRED,
        OrderState.EXPIRED,
    )


def test_pending_expiration_must_be_supported_and_future() -> None:
    broker = _ready(symbols=(fx_symbol(expiration_flags_raw=1),))
    day = _pending(BrokerOrderType.BUY_LIMIT, "1.07500", time_policy=TimePolicy.DAY)
    assert broker.send(day).retcode == TradeRetcode.INVALID_EXPIRATION
    broker.set_symbol(fx_symbol())
    past = _pending(BrokerOrderType.BUY_LIMIT, "1.07500", time_policy=TimePolicy.SPECIFIED, expiration=START_SERVER_S)
    assert broker.send(past).retcode == TradeRetcode.INVALID_EXPIRATION


def test_pending_without_margin_is_rejected_at_trigger() -> None:
    broker = _ready()
    order = broker.send(_pending(BrokerOrderType.BUY_LIMIT, "1.07900", volume=Decimal("0.2"))).order_ticket
    quote(broker, "1.07890", "1.07899")
    assert broker.positions() == ()
    (history,) = [o for o in broker.history_orders(0, 2**40) if o.ticket == order]
    assert history.state is OrderState.REJECTED


# -------------------------------------------------------------------------------------- stops, objectifs, gestion


def test_modify_stops() -> None:
    broker = _ready()
    ticket = broker.send(market(BUY, sl="1.07900")).order_ticket
    assert ticket is not None

    def sltp(sl: str | None, tp: str | None = None, position: int = ticket) -> TradeRetcode | int:
        request = BrokerRequest(
            action=TradeAction.SLTP,
            symbol=FX,
            position_ticket=position,
            stop_loss=Decimal(sl) if sl else None,
            take_profit=Decimal(tp) if tp else None,
        )
        return broker.send(request).retcode

    assert sltp("1.07900") == TradeRetcode.NO_CHANGES
    assert sltp("1.07995") == TradeRetcode.INVALID_STOPS
    assert sltp("1.07950", "1.08100") == TradeRetcode.DONE
    assert broker.positions()[0].stop_loss == Decimal("1.0795")
    assert sltp("1.07950", position=4242) == TradeRetcode.POSITION_CLOSED
    quote(broker, "1.07953", "1.07963")  # à 3 points du stop : niveau de gel de 5 points
    assert sltp("1.07900", "1.08100") == TradeRetcode.FROZEN
    assert sltp(None, "1.08100") == TradeRetcode.FROZEN


def test_stop_loss_closes_at_the_gap_price() -> None:
    broker = _ready()
    ticket = broker.send(market(BUY, "0.01", sl="1.07900", tp="1.08300")).order_ticket
    quote(broker, "1.07850", "1.07860")  # écart au-delà du stop
    assert broker.positions() == ()
    (out,) = [d for d in broker.history_deals(0, 2**40, position_ticket=ticket) if d.entry_raw == DealEntryRaw.OUT]
    assert (out.reason_raw, out.price, out.profit) == (DealReasonRaw.SL, Decimal("1.07850"), Decimal("-1.60"))
    assert out.comment == "[sl 1.07900]"


def test_take_profit_on_a_sell() -> None:
    broker = _ready()
    ticket = broker.send(market(SELL, "0.01", sl="1.08200", tp="1.07800")).order_ticket
    quote(broker, "1.07790", "1.07800")
    (out,) = [d for d in broker.history_deals(0, 2**40, position_ticket=ticket) if d.entry_raw == DealEntryRaw.OUT]
    assert (out.reason_raw, out.price, out.type_raw) == (DealReasonRaw.TP, Decimal("1.07800"), DealTypeRaw.BUY)


def test_manual_position_without_stop_is_visible() -> None:
    broker = _ready()
    ticket = broker.inject_position(FX, Side.SELL, Decimal("0.01"))
    (position,) = broker.positions()
    assert (position.ticket, position.stop_loss, position.reason_raw, position.magic) == (
        ticket,
        None,
        DealReasonRaw.CLIENT,
        0,
    )


def test_broker_stop_out_closes_the_worst_position() -> None:
    broker = _ready(account=account(balance=Decimal(20)))
    small = broker.send(market(BUY, "0.01")).order_ticket
    assert small is not None
    assert broker.account_info().margin_level_pct == Decimal("199.00")
    quote(broker, "1.07100", "1.07110")  # perte de 9 USD : niveau de marge 110 %
    assert broker.positions()
    quote(broker, "1.06500", "1.06510")  # perte de 15,10 USD : niveau 49 %, stop-out
    assert broker.positions() == ()
    (out,) = [d for d in broker.history_deals(0, 2**40) if d.entry_raw == DealEntryRaw.OUT]
    assert out.reason_raw == DealReasonRaw.SO
    assert out.comment.startswith("[so ")
    assert broker.account_info().balance == Decimal("4.90")


# ------------------------------------------------------------------------------------------------------------ swaps


def test_nightly_swaps_with_triple_wednesday_and_free_weekend() -> None:
    clock = FixedClock(START)  # lundi 10:00 serveur
    broker = make_broker(clock, symbols=(fx_symbol(), gold_symbol()), account=account(balance=Decimal(1000)))
    quote(broker, "1.08000", "1.08010")
    quote(broker, "2000.00", "2000.30", symbol=GOLD)
    fx_ticket = broker.send(market(BUY, "0.10")).order_ticket  # -5 points par nuit : -0,50 USD
    gold_ticket = broker.send(market(SELL, "0.01", symbol=GOLD)).order_ticket  # +0,5 USD par lot : +0,01 USD
    nights = []
    for _ in range(7):
        clock.advance(timedelta(days=1).total_seconds())
        broker.sync()
        nights.append(next(p.swap for p in broker.positions() if p.ticket == fx_ticket))
    # nuits de lundi, mardi, mercredi (triple), jeudi, vendredi, samedi (rien), dimanche (rien)
    assert nights == [
        Decimal("-0.50"),
        Decimal("-1.00"),
        Decimal("-2.50"),
        Decimal("-3.00"),
        Decimal("-3.50"),
        Decimal("-3.50"),
        Decimal("-3.50"),
    ]
    gold = next(p for p in broker.positions() if p.ticket == gold_ticket)
    assert gold.swap == Decimal("0.07")
    assert broker.account_info().equity == Decimal(1000) + sum(p.profit + p.swap for p in broker.positions())
    assert fx_ticket is not None
    broker.send(close(fx_ticket, SELL, "0.05"))
    (out,) = [d for d in broker.history_deals(0, 2**40, position_ticket=fx_ticket) if d.entry_raw == DealEntryRaw.OUT]
    assert out.swap == Decimal("-1.75")
    assert next(p.swap for p in broker.positions() if p.ticket == fx_ticket) == Decimal("-1.75")


def test_position_opened_after_midnight_pays_no_swap_for_the_past_night() -> None:
    clock = FixedClock(START)
    broker = _ready(clock)
    clock.advance(timedelta(hours=13, minutes=59).total_seconds())  # 23:59 serveur
    broker.sync()
    clock.advance(120)  # 00:01 : minuit franchi avant l'ouverture
    broker.send(market(BUY, "0.10"))
    clock.advance(60)
    broker.sync()
    assert broker.positions()[0].swap == 0


# ------------------------------------------------------------------------------------------------- configuration


def test_configuration_errors() -> None:
    with pytest.raises(FakeBrokerConfigError, match="double"):
        make_broker(symbols=(fx_symbol(), fx_symbol()))
    with pytest.raises(FakeBrokerConfigError, match="swap"):
        fx_symbol(swap_mode=5)
    with pytest.raises(FakeBrokerConfigError, match="swap"):
        fx_symbol(swap_mode=42)
    with pytest.raises(FakeBrokerConfigError, match="positives"):
        fx_symbol(margin_per_lot=Decimal(-1))
    with pytest.raises(FakeBrokerConfigError, match="séance"):
        FakeSession(day=7, start_minute=0, end_minute=10)
    with pytest.raises(FakeBrokerConfigError, match="séance"):
        FakeSession(day=1, start_minute=10, end_minute=10)
    broker = make_broker()
    with pytest.raises(BrokerSymbolError):
        broker.set_symbol(replace(fx_symbol(), info=replace(fx_symbol().info, name="OTHER")))
    assert isinstance(fx_symbol(), FakeSymbol)
