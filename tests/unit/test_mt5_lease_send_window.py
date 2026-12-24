"""Le dernier contrôle avant ``order_send`` : le bail du terminal est-il prouvé depuis moins de 20 s ? (risque A, A2)

Un processus suspendu entre sa dernière réservation et l'appel (machine virtuelle figée, ramasse-miettes) n'envoie
rien au réveil si sa preuve a vieilli : un successeur a pu reprendre le bail. Le refus lève
``BrokerDisconnectedError`` : rien n'a été transmis, c'est certain. Une sortie est refusée de même ; elle n'attend
rien, sa prochaine commande part dès un battement réussi.
"""

from __future__ import annotations

import pytest

from tests.fake_broker_support import LOGIN, PASSWORD, SERVER, close, make_broker, market, quote
from tests.mt5_simulator import SimulatedMt5
from tests.mt5_support import FakeTime, demo_config, policy
from traderia.core.contracts.enums import Side
from traderia.core.ports import BrokerDisconnectedError, BrokerOrderType
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.lease_window import LeaseProof
from traderia.mt5.rate_limit import RateLimiter

pytestmark = pytest.mark.unit

BUY = market(BrokerOrderType.BUY, sl="1.09000")


class Proof:
    def __init__(self, at: float | None) -> None:
        self.at = at

    def proven_at(self) -> float | None:
        return self.at


def ready(lease: LeaseProof | None) -> tuple[Mt5Broker, SimulatedMt5, FakeBroker, FakeTime]:
    broker = make_broker(connect=False)
    sim = SimulatedMt5(broker)
    time = FakeTime()
    limiter = RateLimiter(policy(), monotonic=time.monotonic, sleep=time.sleep)
    adapter = Mt5Broker(sim, demo_config(), limiter, trading_enabled=True, monotonic=time.monotonic, lease=lease)
    adapter.connect(LOGIN, SERVER, PASSWORD)
    quote(broker, "1.10000", "1.10010")
    return adapter, sim, broker, time


def proven_now(time: FakeTime) -> Proof:
    return Proof(time.monotonic())


@pytest.mark.parametrize(("pause", "sent"), [(5.0, True), (19.999, True), (20.0, False), (25.0, False)])
def test_a_call_after_a_pause_is_sent_only_under_twenty_seconds_of_proof(pause: float, sent: bool) -> None:
    proof = Proof(None)
    adapter, sim, broker, time = ready(proof)
    call = adapter.prepare_send(BUY)
    proof.at = time.monotonic()
    time.sleep(pause)  # suspension entre la préparation et l'appel
    if sent:
        call()
        assert sim.calls[-1] == "order_send" and broker.send_count == 1
    else:
        with pytest.raises(BrokerDisconnectedError, match="bail"):
            call()
        assert "order_send" not in sim.calls and broker.send_count == 0


def test_a_heartbeat_during_the_pause_renews_the_proof() -> None:
    proof = Proof(None)
    adapter, sim, _, time = ready(proof)
    call = adapter.prepare_send(BUY)
    proof.at = time.monotonic()
    time.sleep(15)
    proof.at = time.monotonic()  # battement réussi
    time.sleep(15)
    call()
    assert sim.calls[-1] == "order_send"


def test_without_a_lease_or_a_proof_nothing_is_sent() -> None:
    """Une valeur inconnue n'est jamais zéro : en trading, une preuve absente refuse l'envoi."""
    for lease in (None, Proof(None)):
        adapter, sim, broker, _ = ready(lease)
        call = adapter.prepare_send(BUY)
        with pytest.raises(BrokerDisconnectedError, match="bail"):
            call()
        assert "order_send" not in sim.calls and broker.send_count == 0


def test_an_exit_is_refused_the_same_way_and_sent_once_the_proof_is_renewed() -> None:
    proof = Proof(None)
    adapter, sim, broker, time = ready(proof)
    proof.at = time.monotonic()
    adapter.prepare_send(BUY)()
    [held] = broker.positions()
    side = BrokerOrderType.SELL if held.side is Side.BUY else BrokerOrderType.BUY
    time.sleep(25)
    with pytest.raises(BrokerDisconnectedError, match="bail"):
        adapter.prepare_send(close(held.ticket, side, str(held.volume)), closing=held)()
    assert len(broker.positions()) == 1
    proof.at = time.monotonic()  # battement réussi : la sortie suivante part
    adapter.prepare_send(close(held.ticket, side, str(held.volume)), closing=held)()
    assert broker.positions() == () and sim.calls.count("order_send") == 2


def test_a_read_only_connector_needs_no_lease() -> None:
    """Hors trading, rien ne s'envoie : le connecteur d'observation se construit sans bail."""
    broker = make_broker(connect=False)
    time = FakeTime()
    limiter = RateLimiter(policy(), monotonic=time.monotonic, sleep=time.sleep)
    adapter = Mt5Broker(SimulatedMt5(broker), demo_config(), limiter, monotonic=time.monotonic)
    adapter.connect(LOGIN, SERVER, PASSWORD)
    assert adapter.verified and not adapter.trading_enabled
