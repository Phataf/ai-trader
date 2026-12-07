"""Envoi par l'adaptateur MT5 sous pannes : « rien transmis » seulement si c'est certain (constaté avant
``order_send``) ; toute autre défaillance donne une issue INCONNUE, puis réconciliation sur plusieurs preuves (jamais
de renvoi) : réponse perdue, exécution partielle, commentaire tronqué par le serveur."""

from __future__ import annotations

from decimal import Decimal

import pytest

from tests.fake_broker_support import (
    COMMENT,
    FX,
    LOGIN,
    MAGIC,
    PASSWORD,
    SERVER,
    START_SERVER_S,
    make_broker,
    market,
    quote,
)
from tests.mt5_simulator import SimulatedMt5
from tests.mt5_support import make_adapter
from traderia.core.contracts.enums import Side
from traderia.core.ports import BrokerDisconnectedError, BrokerOrderType, FillingPolicy, TradeRetcode
from traderia.mt5.adapter import Mt5Broker, Mt5OutcomeUnknownError
from traderia.mt5.errors import Mt5LastError
from traderia.mt5.fake_broker import (
    DisconnectBeforeSend,
    DisconnectDuringSend,
    FakeBroker,
    ForceRetcode,
    LoseResponse,
    PartialFill,
    Timeout,
)
from traderia.mt5.reconcile import CommentMatch, ReconcileQuery, ReconcileResult, ReconcileStatus, reconcile

pytestmark = pytest.mark.fault

WINDOW = (START_SERVER_S - 60, START_SERVER_S + 3600)


def ready() -> tuple[Mt5Broker, SimulatedMt5, FakeBroker]:
    broker = make_broker(connect=False)
    adapter, sim, _ = make_adapter(broker, trading_enabled=True)
    adapter.connect(LOGIN, SERVER, PASSWORD)
    quote(broker, "1.10000", "1.10010")
    return adapter, sim, broker


def query(volume: str = "0.01", **overrides: object) -> ReconcileQuery:
    base: dict[str, object] = {
        "comment": COMMENT,
        "magic": MAGIC,
        "symbol": FX,
        "volume": Decimal(volume),
        "order_type": BrokerOrderType.BUY,
        "window_start": WINDOW[0],
        "window_end": WINDOW[1],
    }
    base.update(overrides)
    return ReconcileQuery(**base)  # type: ignore[arg-type]


def result(adapter: Mt5Broker, volume: str = "0.01") -> ReconcileResult:
    return reconcile(adapter, query(volume))


def find(adapter: Mt5Broker) -> ReconcileStatus:
    return result(adapter).status


def test_session_known_lost_before_the_call_is_certain_non_transmission() -> None:
    adapter, sim, broker = ready()
    adapter.mark_lost()
    with pytest.raises(BrokerDisconnectedError):
        adapter.send(market(BrokerOrderType.BUY))
    assert "order_send" not in sim.calls and broker.send_count == 0


def test_terminal_silent_just_before_the_call_is_certain_non_transmission() -> None:
    adapter, sim, broker = ready()
    sim.fail_next("terminal_info", int(Mt5LastError.RES_E_INTERNAL_FAIL_CONNECT))
    with pytest.raises(BrokerDisconnectedError):
        adapter.send(market(BrokerOrderType.BUY))
    assert "order_send" not in sim.calls and broker.send_count == 0
    assert not adapter.session_open


def test_server_link_down_just_before_the_call_is_certain_non_transmission() -> None:
    adapter, sim, broker = ready()
    broker.lose_server_link()
    with pytest.raises(BrokerDisconnectedError):
        adapter.send(market(BrokerOrderType.BUY))
    assert "order_send" not in sim.calls and broker.send_count == 0


def test_lost_response_is_unknown_then_found_by_comment() -> None:
    adapter, _, broker = ready()
    broker.script_send(LoseResponse())
    with pytest.raises(Mt5OutcomeUnknownError) as info:
        adapter.send(market(BrokerOrderType.BUY, sl="1.09000"))
    assert info.value.code == int(Mt5LastError.RES_E_INTERNAL_FAIL_TIMEOUT)
    assert not adapter.session_open  # liaison suspecte : reconnexion et revérification avant de réconcilier
    adapter.connect(LOGIN, SERVER, PASSWORD)
    found = result(adapter)
    assert found.status is ReconcileStatus.FILLED and found.final
    assert found.matched[0].comment_match is CommentMatch.EXACT
    assert {"SYMBOL", "VOLUME", "ORDER_TYPE", "DEAL_DIRECTION"} <= set(found.matched[0].evidence)


def test_terminal_lost_inside_the_package_is_unknown_even_if_nothing_was_sent() -> None:
    # Le paquet officiel ne dit pas si la demande est partie : l'adaptateur ne présume jamais « rien transmis ».
    adapter, _, broker = ready()
    broker.script_send(DisconnectBeforeSend())
    with pytest.raises(Mt5OutcomeUnknownError):
        adapter.send(market(BrokerOrderType.BUY))
    assert not adapter.session_open


@pytest.mark.parametrize("executed", [True, False])
def test_terminal_lost_during_the_call_is_unknown(executed: bool) -> None:
    adapter, _, broker = ready()
    broker.script_send(DisconnectDuringSend(executed=executed))
    with pytest.raises(Mt5OutcomeUnknownError):
        adapter.send(market(BrokerOrderType.BUY))
    assert not adapter.session_open
    broker.connect(LOGIN, SERVER, PASSWORD)
    adapter.connect(LOGIN, SERVER, PASSWORD)
    expected = ReconcileStatus.FILLED if executed else ReconcileStatus.NO_TRACE
    assert find(adapter) is expected


def test_exception_inside_order_send_is_unknown_and_chained() -> None:
    adapter, sim, _ = ready()
    sim.raise_on_send = OSError("pipe broken")
    with pytest.raises(Mt5OutcomeUnknownError) as info:
        adapter.send(market(BrokerOrderType.BUY))
    assert isinstance(info.value.__cause__, OSError)
    assert not adapter.session_open


def test_empty_answer_with_a_permanent_code_is_still_unknown() -> None:
    adapter, sim, _ = ready()
    sim.fail_next("order_send", int(Mt5LastError.RES_E_INVALID_PARAMS))
    with pytest.raises(Mt5OutcomeUnknownError) as info:
        adapter.send(market(BrokerOrderType.BUY))
    assert info.value.code == int(Mt5LastError.RES_E_INVALID_PARAMS)
    assert adapter.session_open  # code permanent : la session n'est pas tenue pour perdue


@pytest.mark.parametrize("executed", [True, False])
def test_timeout_retcode_is_preserved_and_uncertain(executed: bool) -> None:
    adapter, _, broker = ready()
    broker.script_send(Timeout(executed=executed))
    result = adapter.send(market(BrokerOrderType.BUY))
    assert result.retcode == int(TradeRetcode.TIMEOUT) and result.uncertain


def test_unknown_retcode_is_preserved_and_uncertain() -> None:
    adapter, _, broker = ready()
    broker.script_send(ForceRetcode(10099, "unexpected"))
    result = adapter.send(market(BrokerOrderType.BUY))
    assert result.retcode == 10099 and result.known_retcode is None and result.uncertain


def test_ambiguous_traces_require_a_human() -> None:
    adapter, _, broker = ready()
    broker.inject_position("TESTFX", Side.BUY, Decimal("0.01"), magic=MAGIC, comment=COMMENT)
    broker.inject_position("TESTFX", Side.BUY, Decimal("0.01"), magic=MAGIC, comment=COMMENT)
    assert find(adapter) is ReconcileStatus.AMBIGUOUS


def test_reconcile_refuses_an_empty_window() -> None:
    with pytest.raises(ValueError, match="fenêtre"):
        query(window_start=10, window_end=10)


def test_partial_fill_with_lost_response_is_found_as_partial() -> None:
    adapter, _, broker = ready()
    broker.script_send(PartialFill(Decimal("0.01")), LoseResponse())
    with pytest.raises(Mt5OutcomeUnknownError):
        adapter.send(market(BrokerOrderType.BUY, "0.02", filling=FillingPolicy.IOC))
    adapter.connect(LOGIN, SERVER, PASSWORD)
    found = result(adapter, "0.02")
    assert found.status is ReconcileStatus.PARTIALLY_FILLED and found.final  # le reste est annulé (IOC)
    assert found.filled_volume == Decimal("0.01")


def test_comment_truncated_by_the_server_is_still_recognised() -> None:
    broker = make_broker(connect=False, comment_max_length=12)
    adapter, _, _ = make_adapter(broker, trading_enabled=True)
    adapter.connect(LOGIN, SERVER, PASSWORD)
    quote(broker, "1.10000", "1.10010")
    broker.script_send(LoseResponse())
    with pytest.raises(Mt5OutcomeUnknownError):
        adapter.send(market(BrokerOrderType.BUY))
    adapter.connect(LOGIN, SERVER, PASSWORD)
    found = result(adapter)
    assert found.status is ReconcileStatus.FILLED
    assert found.matched[0].comment_match is CommentMatch.TRUNCATED
