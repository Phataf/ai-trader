"""Envoi en deux temps par l'adaptateur (jalon 1.7.2) : ``prepare_send`` attend le quota et vérifie la liaison, puis
rend un appel qui va droit à ``order_send``. L'arrêt d'urgence se relit entre les deux. Module MetaTrader5 simulé."""

from __future__ import annotations

import pytest

from tests.fake_broker_support import LOGIN, PASSWORD, SERVER, make_broker, market, quote
from tests.mt5_simulator import SimulatedMt5
from tests.mt5_support import FakeTime, make_adapter
from traderia.core.ports import BrokerDisconnectedError, BrokerOrderType, SendOutcome
from traderia.mt5.adapter import Mt5Broker, TradingDisabledError
from traderia.mt5.fake_broker import FakeBroker

pytestmark = pytest.mark.unit

BUY = market(BrokerOrderType.BUY, sl="1.09000")


def ready(time: FakeTime | None = None) -> tuple[Mt5Broker, SimulatedMt5, FakeBroker, FakeTime]:
    broker = make_broker(connect=False)
    adapter, sim, clock = make_adapter(broker, trading_enabled=True, time=time)
    adapter.connect(LOGIN, SERVER, PASSWORD)
    quote(broker, "1.10000", "1.10010")
    return adapter, sim, broker, clock


def test_the_prepared_call_goes_straight_to_order_send() -> None:
    adapter, sim, broker, clock = ready()
    call = adapter.prepare_send(BUY)
    assert clock.sleeps  # le seau des ordres part vide : l'attente a eu lieu ici
    assert "order_send" not in sim.calls and broker.send_count == 0
    calls, waits, now = len(sim.calls), len(clock.sleeps), clock.now
    assert call().outcome is SendOutcome.EXECUTED
    assert sim.calls[calls:] == ["order_send"]  # aucune autre lecture du terminal
    assert len(clock.sleeps) == waits and clock.now == now  # aucune attente


class LinkLostWhileWaiting(FakeTime):
    """La liaison tombe pendant l'attente longue, celle du quota des ordres (l'attente d'une lecture dure 0,3 s)."""

    armed: FakeBroker | None = None

    def sleep(self, seconds: float) -> None:
        super().sleep(seconds)
        if self.armed is not None and seconds > 1:
            self.armed.lose_server_link()
            self.armed = None


def test_the_link_is_checked_after_the_wait_for_the_quota() -> None:
    time = LinkLostWhileWaiting()
    adapter, sim, broker, _ = ready(time)
    time.armed = broker
    with pytest.raises(BrokerDisconnectedError):
        adapter.prepare_send(BUY)
    assert time.armed is None and "order_send" not in sim.calls


def test_a_lost_link_fails_the_preparation() -> None:
    adapter, sim, broker, _ = ready()
    broker.lose_server_link()
    with pytest.raises(BrokerDisconnectedError):
        adapter.prepare_send(BUY)
    assert "order_send" not in sim.calls


@pytest.mark.parametrize("reconnect", [False, True])
def test_a_call_does_not_outlive_its_session(reconnect: bool) -> None:
    adapter, sim, _, _ = ready()
    call = adapter.prepare_send(BUY)
    adapter.mark_lost()
    if reconnect:
        adapter.connect(LOGIN, SERVER, PASSWORD)  # une autre session : les vérifications de l'ancienne ne valent plus
    with pytest.raises(BrokerDisconnectedError):  # certain : rien n'a été transmis
        call()
    assert "order_send" not in sim.calls


def test_a_prepared_call_is_used_once() -> None:
    adapter, _, broker, _ = ready()
    call = adapter.prepare_send(BUY)
    call()
    with pytest.raises(RuntimeError):
        call()
    assert broker.send_count == 1


def test_each_preparation_takes_one_request_of_the_quota() -> None:
    adapter, _, _, clock = ready()
    adapter.prepare_send(BUY)
    before = clock.now
    adapter.prepare_send(BUY)  # la première n'est pas partie : sa place reste comptée (prudence)
    assert clock.now - before >= 3


def test_a_read_only_adapter_prepares_nothing() -> None:
    adapter, sim, _ = make_adapter(make_broker(connect=False), trading_enabled=False)
    adapter.connect(LOGIN, SERVER, PASSWORD)
    with pytest.raises(TradingDisabledError):
        adapter.prepare_send(BUY)
    assert "order_send" not in sim.calls
