"""Exécution instantanée du faux terminal : le prix demandé borne l'exécution, sauf celles que le serveur décide seul.

Choix de simulation ``H-FAKE-06`` : rien ici n'est une mesure XM. Seuls les essais de ``price_required`` portent sur un
comportement neuf ; les autres couvrent une règle qui existait déjà."""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest

from tests.fake_broker_support import account, close, fx_symbol, make_broker, market, quote
from traderia.core.ports import BrokerOrderType, BrokerRequest, DealReasonRaw, FillingPolicy, TradeRetcode
from traderia.mt5.fake_broker import FakeBroker, Latency, Slippage

pytestmark = pytest.mark.unit

D = Decimal
BUY, SELL = BrokerOrderType.BUY, BrokerOrderType.SELL
INSTANT, AT_MARKET = 1, 2
EPOCH_END = 2**33


def ready(mode: int = INSTANT, *, price_required: bool = False, balance: str = "100") -> FakeBroker:
    """Offre 1,08000, demande 1,08010 : un point vaut 0,00001."""
    symbol = fx_symbol(execution_mode_raw=mode)
    if price_required:
        symbol = replace(symbol, price_required=True)
    broker = make_broker(account=account(balance=D(balance)), symbols=(symbol,))
    quote(broker, "1.08000", "1.08010")
    return broker


def moving(bid: str, ask: str, mode: int = INSTANT) -> FakeBroker:
    """Une vraie cotation arrive pendant l'envoi suivant, après la lecture du prix par l'appelant."""

    def arrives(ms: int) -> None:
        assert ms == 200
        quote(broker, bid, ask)

    broker: FakeBroker = make_broker(symbols=(fx_symbol(execution_mode_raw=mode),), latency_hook=arrives)
    quote(broker, "1.08000", "1.08010")
    broker.script_send(Latency(ms=200))
    return broker


def left_nothing(broker: FakeBroker) -> bool:
    return (broker.positions(), broker.open_orders(), broker.history_orders(0, EPOCH_END)) == ((), (), ()) and (
        broker.history_deals(0, EPOCH_END) == ()
    )


# --- l'écart autorisé -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("order_type", "price"), [(BUY, "1.08010"), (SELL, "1.08000")])
@pytest.mark.parametrize(("slip", "retcode"), [(20, TradeRetcode.DONE), (21, TradeRetcode.REQUOTE)])
def test_the_signed_gap_is_accepted_to_the_point_and_refused_beyond(
    order_type: BrokerOrderType, price: str, slip: int, retcode: TradeRetcode
) -> None:
    broker = ready()
    broker.script_send(Slippage(points=slip))
    result = broker.send(market(order_type, price=D(price), deviation_points=20))
    assert result.retcode == retcode
    if retcode is TradeRetcode.REQUOTE:
        assert left_nothing(broker)
        assert (result.order_ticket, result.deal_ticket) == (None, None)
        return
    (held,) = broker.positions()
    moved = D("0.00001") * slip
    assert held.open_price == D(price) + (moved if order_type is BUY else -moved)


@pytest.mark.parametrize(
    ("order_type", "price", "arrival", "filled"),
    [
        (BUY, "1.08010", ("1.08005", "1.08015"), "1.08015"),
        (BUY, "1.08010", ("1.08006", "1.08016"), None),
        (SELL, "1.08000", ("1.07995", "1.08005"), "1.07995"),
        (SELL, "1.08000", ("1.07994", "1.08004"), None),
        (BUY, "1.08010", ("1.07995", "1.08005"), "1.08005"),  # meilleur, dans l'écart : au prix d'arrivée
        (BUY, "1.08010", ("1.07994", "1.08004"), None),  # meilleur, au-delà de l'écart : refusé aussi
        (SELL, "1.08000", ("1.08006", "1.08016"), None),
    ],
)
def test_a_quote_that_arrives_during_the_send_decides_the_fill(
    order_type: BrokerOrderType, price: str, arrival: tuple[str, str], filled: str | None
) -> None:
    broker = moving(*arrival)
    result = broker.send(market(order_type, price=D(price), deviation_points=5))
    if filled is None:
        assert result.retcode == TradeRetcode.REQUOTE and left_nothing(broker)
        return
    (held,) = broker.positions()
    assert (result.retcode, result.price, held.open_price) == (TradeRetcode.DONE, D(filled), D(filled))


def test_at_market_nothing_caps_the_price() -> None:
    """La simulation ne cache pas l'absence de plafond : c'est ce que l'ADR 0050 refuse à l'entrée."""
    broker = moving("1.09000", "1.09010", mode=AT_MARKET)
    assert broker.send(market(BUY, price=D("1.08010"), deviation_points=0)).retcode == TradeRetcode.DONE
    assert broker.positions()[0].open_price == D("1.09010")


# --- fermetures et exécutions du serveur ------------------------------------------------------------------------------


def test_a_close_beyond_the_gap_is_refused_and_leaves_the_position_whole() -> None:
    broker = ready()
    ticket = broker.send(market(BUY, price=D("1.08010"), sl="1.07900")).order_ticket
    assert ticket is not None
    held = broker.positions()
    broker.script_send(Slippage(points=6))
    asked = close(ticket, SELL, "0.01", price=D("1.08000"), deviation_points=5)
    assert broker.send(asked).retcode == TradeRetcode.REQUOTE
    assert broker.positions() == held
    assert broker.send(asked).retcode == TradeRetcode.DONE
    assert broker.positions() == ()


@pytest.mark.parametrize(
    ("levels", "bid", "reason"),
    [
        ({"sl": "1.07900"}, "1.07000", DealReasonRaw.SL),
        ({"tp": "1.08100"}, "1.09000", DealReasonRaw.TP),
        ({}, "1.07100", DealReasonRaw.SO),
    ],
)
def test_the_server_closes_at_the_price_of_the_moment_whatever_the_gap(
    levels: dict[str, str], bid: str, reason: DealReasonRaw
) -> None:
    broker = ready(balance="100" if levels else "10.50")
    entry = market(BUY, price=D("1.08010"), deviation_points=0, sl=levels.get("sl"), tp=levels.get("tp"))
    assert broker.send(entry).retcode == TradeRetcode.DONE
    quote(broker, bid, str(D(bid) + D("0.00010")))
    assert broker.positions() == ()
    last = broker.history_deals(0, EPOCH_END)[-1]
    assert (last.price, last.reason_raw) == (D(bid), int(reason))


# --- une demande sans prix : comportement neuf ------------------------------------------------------------------------


def without_price(order_type: BrokerOrderType = BUY, **over: object) -> BrokerRequest:
    return market(order_type, deviation_points=5, **over)  # type: ignore[arg-type]


@pytest.mark.parametrize("filling", [FillingPolicy.FOK, FillingPolicy.IOC])
def test_an_instant_entry_without_a_price_is_refused_when_the_symbol_requires_one(filling: FillingPolicy) -> None:
    broker = ready(price_required=True)
    asked = without_price(filling=filling)
    assert broker.check(asked).retcode == TradeRetcode.INVALID_PRICE
    assert broker.send(asked).retcode == TradeRetcode.INVALID_PRICE
    assert left_nothing(broker)


def test_an_instant_close_without_a_price_is_refused_too_and_keeps_the_position() -> None:
    broker = ready(price_required=True)
    ticket = broker.send(market(BUY, price=D("1.08010"))).order_ticket
    assert ticket is not None
    assert broker.send(close(ticket, SELL, "0.01")).retcode == TradeRetcode.INVALID_PRICE
    assert [p.ticket for p in broker.positions()] == [ticket]
    assert broker.send(close(ticket, SELL, "0.01", price=D("1.08000"))).retcode == TradeRetcode.DONE


def test_the_requirement_is_off_unless_it_is_written() -> None:
    assert fx_symbol(execution_mode_raw=INSTANT).price_required is False
    assert ready().send(without_price()).retcode == TradeRetcode.DONE


def test_the_requirement_says_nothing_at_market() -> None:
    assert ready(AT_MARKET, price_required=True).send(without_price()).retcode == TradeRetcode.DONE
