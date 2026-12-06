"""Pannes programmables du faux terminal (docs/TESTING.md §4 et §5) : ce que la passerelle devra savoir traiter."""

from __future__ import annotations

from decimal import Decimal

import pytest

from tests.fake_broker_support import (
    COMMENT,
    FX,
    LOGIN,
    PASSWORD,
    SERVER,
    START,
    START_SERVER_S,
    make_broker,
    market,
    quote,
)
from traderia.core.ports import (
    BrokerConnectionError,
    BrokerDisconnectedError,
    BrokerOrderType,
    BrokerOutcomeUnknownError,
    DealEntryRaw,
    FillingPolicy,
    FixedClock,
    TradeRetcode,
)
from traderia.mt5.fake_broker import (
    DisconnectBeforeSend,
    DisconnectDuringSend,
    FakeBroker,
    FakeBrokerConfigError,
    ForceRetcode,
    Latency,
    LoseResponse,
    PartialFill,
    Slippage,
    Timeout,
)

pytestmark = pytest.mark.fault

BUY, SELL = BrokerOrderType.BUY, BrokerOrderType.SELL


def _ready(clock: FixedClock | None = None, **kwargs: object) -> FakeBroker:
    broker = make_broker(clock, **kwargs)  # type: ignore[arg-type]
    quote(broker, "1.08000", "1.08010")
    return broker


def test_lost_response_after_execution_is_found_again_by_comment() -> None:
    """Réponse perdue : l'ordre est exécuté au serveur, l'appelant ne le sait pas. Il le retrouve par le commentaire
    (réconciliation), sans renvoyer."""
    broker = _ready()
    broker.script_send(LoseResponse())
    with pytest.raises(BrokerOutcomeUnknownError):
        broker.send(market(BUY, sl="1.07900"))
    (position,) = broker.positions(comment=COMMENT)
    (deal,) = broker.history_deals(START_SERVER_S, START_SERVER_S + 1, comment=COMMENT)
    assert deal.position_ticket == position.ticket and deal.entry_raw == DealEntryRaw.IN
    assert broker.send_count == 1


@pytest.mark.parametrize("executed", [False, True])
def test_timeout_outcome_is_uncertain(executed: bool) -> None:
    broker = _ready()
    broker.script_send(Timeout(executed=executed))
    result = broker.send(market(BUY))
    assert result.retcode == TradeRetcode.TIMEOUT and result.uncertain and not result.executed
    assert result.order_ticket is None
    assert len(broker.positions(comment=COMMENT)) == int(executed)


def test_terminal_lost_before_transmission_executes_nothing() -> None:
    broker = _ready()
    broker.script_send(DisconnectBeforeSend())
    with pytest.raises(BrokerDisconnectedError):
        broker.send(market(BUY))
    with pytest.raises(BrokerDisconnectedError):
        broker.positions()
    broker.connect(LOGIN, SERVER, PASSWORD)
    assert broker.positions() == ()
    assert broker.send(market(BUY)).retcode == TradeRetcode.DONE


@pytest.mark.parametrize(
    "retcode",
    [
        TradeRetcode.REQUOTE,
        TradeRetcode.PRICE_CHANGED,
        TradeRetcode.MARKET_CLOSED,
        TradeRetcode.INVALID_VOLUME,
        TradeRetcode.INVALID_FILL,
        TradeRetcode.CLIENT_DISABLES_AT,
        TradeRetcode.TOO_MANY_REQUESTS,
        TradeRetcode.REJECT,
    ],
)
def test_forced_refusals_execute_nothing(retcode: TradeRetcode) -> None:
    broker = _ready()
    broker.script_send(ForceRetcode(retcode))
    result = broker.send(market(BUY))
    assert result.retcode == retcode and not result.executed
    assert broker.positions() == ()
    assert broker.send(market(BUY)).retcode == TradeRetcode.DONE  # le scénario ne vaut que pour un envoi


def test_a_forced_code_cannot_fake_a_success() -> None:
    broker = _ready()
    with pytest.raises(FakeBrokerConfigError):
        broker.script_send(ForceRetcode(TradeRetcode.DONE))


def test_partial_fill_under_ioc_and_refusal_under_fok() -> None:
    broker = _ready()
    broker.script_send(PartialFill(Decimal("0.02")))
    fok = broker.send(market(BUY, "0.05"))
    assert fok.retcode == TradeRetcode.REJECT and broker.positions() == ()
    broker.script_send(PartialFill(Decimal("0.02")))
    ioc = broker.send(market(BUY, "0.05", filling=FillingPolicy.IOC))
    assert ioc.retcode == TradeRetcode.DONE_PARTIAL and ioc.executed
    assert ioc.volume == Decimal("0.02")
    assert broker.positions()[0].volume == Decimal("0.02")
    (order,) = broker.history_orders(0, 2**40)
    assert (order.volume_initial, order.volume_current) == (Decimal("0.05"), Decimal("0.03"))


def test_adverse_slippage_on_both_sides() -> None:
    broker = _ready()
    broker.script_send(Slippage(points=4))
    assert broker.send(market(BUY)).price == Decimal("1.08014")
    broker.script_send(Slippage(points=4))
    assert broker.send(market(SELL)).price == Decimal("1.07996")


def test_latency_is_reported_and_advances_the_clock() -> None:
    clock = FixedClock(START)
    broker = _ready(clock, latency_hook=lambda ms: clock.advance(ms / 1000))
    broker.script_send(Latency(ms=850))
    result = broker.send(market(BUY))
    assert result.latency_ms == 850
    assert clock.now() == START.replace(microsecond=850_000)
    (deal,) = broker.history_deals(0, 2**40)
    assert deal.time_msc == START_SERVER_S * 1000 + 850


def test_scheduled_terminal_loss_then_reconnection() -> None:
    clock = FixedClock(START)
    broker = _ready(clock)
    broker.disconnect_at(START_SERVER_S + 30)
    clock.advance(29)
    assert broker.server_time() == START_SERVER_S + 29
    clock.advance(1)
    with pytest.raises(BrokerDisconnectedError):
        broker.server_time()
    broker.refuse_connections()
    with pytest.raises(BrokerConnectionError):
        broker.connect(LOGIN, SERVER, PASSWORD)
    broker.refuse_connections(False)
    broker.connect(LOGIN, SERVER, PASSWORD)
    assert broker.server_time() == START_SERVER_S + 30


def test_server_link_loss_keeps_data_but_refuses_orders() -> None:
    clock = FixedClock(START)
    broker = _ready(clock)
    broker.disconnect_at(START_SERVER_S + 10, kind="server_link")
    clock.advance(10)
    assert broker.terminal_info().connected is False
    assert broker.last_tick(FX).bid == Decimal("1.08000")
    assert broker.send(market(BUY)).retcode == TradeRetcode.CONNECTION
    assert broker.check(market(BUY)).retcode == TradeRetcode.CONNECTION
    broker.restore_server_link()
    assert broker.send(market(BUY)).retcode == TradeRetcode.DONE
    broker.lose_server_link()
    assert broker.terminal_info().connected is False
    broker.lose_terminal()
    with pytest.raises(BrokerDisconnectedError):
        broker.terminal_info()
    with pytest.raises(FakeBrokerConfigError):
        broker.disconnect_at(START_SERVER_S, kind="network")


@pytest.mark.parametrize("executed", [False, True])
def test_terminal_lost_during_the_call_is_an_unknown_outcome(executed: bool) -> None:
    """Perte pendant l'appel : jamais « rien transmis », même quand rien n'a été exécuté."""
    broker = _ready()
    broker.script_send(DisconnectDuringSend(executed=executed))
    with pytest.raises(BrokerOutcomeUnknownError):
        broker.send(market(BUY, sl="1.07900"))
    with pytest.raises(BrokerDisconnectedError):
        broker.positions()
    broker.connect(LOGIN, SERVER, PASSWORD)
    assert len(broker.positions(comment=COMMENT)) == int(executed)


def test_server_link_loss_answer_is_treated_as_unknown() -> None:
    """``CONNECTION`` : le faux terminal n'exécute rien, mais l'issue reste inconnue tant que H-MT5-03 n'est pas
    vérifiée en démo."""
    broker = _ready()
    broker.lose_server_link()
    result = broker.send(market(BUY))
    assert result.retcode == TradeRetcode.CONNECTION and result.uncertain
