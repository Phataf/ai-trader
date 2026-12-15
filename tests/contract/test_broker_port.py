"""Port courtier (jalon 1.3) : forme des demandes, codes de retour, conformité du faux terminal, absence de toute
fonction de mouvement de fonds ou de modification du compte (règle absolue 1)."""

from __future__ import annotations

import inspect
from decimal import Decimal

import pytest

from tests.fake_broker_support import FX, make_broker
from traderia.core.contracts.enums import DataOrigin
from traderia.core.ports import (
    CHECK_OK,
    EXECUTED_RETCODES,
    REFUSED_RETCODES,
    BarColumns,
    BrokerCheckResult,
    BrokerDisconnectedError,
    BrokerOrderType,
    BrokerOutcomeUnknownError,
    BrokerPort,
    BrokerRequest,
    BrokerTradeResult,
    MarketDataPort,
    SendOutcome,
    TickColumns,
    TimePolicy,
    TradeAction,
    TradeRetcode,
    classify_retcode,
)
from traderia.mt5.fake_broker import FakeBroker

pytestmark = pytest.mark.contract

_FORBIDDEN_WORDS = ("withdraw", "deposit", "transfer", "set_balance", "add_balance", "credit", "password", "leverage")


def test_fake_broker_satisfies_the_ports() -> None:
    broker = make_broker()
    port: BrokerPort = broker  # vérifié par mypy strict
    market_port: MarketDataPort = broker
    assert port.data_origin == market_port.data_origin


@pytest.mark.parametrize("owner", [BrokerPort, MarketDataPort, FakeBroker])
def test_no_fund_movement_nor_account_change_exists(owner: type) -> None:
    names = [n.lower() for n, _ in inspect.getmembers(owner) if not n.startswith("__")]
    offending = [n for n in names if any(word in n for word in _FORBIDDEN_WORDS)]
    assert offending == []


def test_port_lists_every_documented_operation() -> None:
    expected = {
        "connect",
        "disconnect",
        "account_info",
        "terminal_info",
        "server_time",
        "symbol_names",
        "symbol_info",
        "last_tick",
        "ticks_range",
        "bars_range",
        "calc_margin",
        "positions",
        "open_orders",
        "history_orders",
        "history_deals",
        "check",
        "send",
        "data_origin",
    }
    members = {n for n, _ in inspect.getmembers(BrokerPort) if not n.startswith("_")}
    assert expected <= members


@pytest.mark.parametrize(
    "kwargs",
    [
        {"action": TradeAction.DEAL, "symbol": FX, "order_type": BrokerOrderType.BUY},  # sans volume
        {"action": TradeAction.DEAL, "symbol": FX, "order_type": BrokerOrderType.BUY_LIMIT, "volume": Decimal(1)},
        {
            "action": TradeAction.DEAL,
            "symbol": FX,
            "order_type": BrokerOrderType.BUY,
            "volume": Decimal(1),
            "order_ticket": 5,
        },
        {
            "action": TradeAction.PENDING,
            "symbol": FX,
            "order_type": BrokerOrderType.BUY,
            "volume": Decimal(1),
            "price": Decimal(1),
        },
        {"action": TradeAction.PENDING, "symbol": FX, "order_type": BrokerOrderType.BUY_STOP, "volume": Decimal(1)},
        {
            "action": TradeAction.PENDING,
            "symbol": FX,
            "order_type": BrokerOrderType.BUY_STOP,
            "volume": Decimal(1),
            "price": Decimal(1),
            "position_ticket": 3,
        },
        {"action": TradeAction.SLTP, "symbol": FX},
        {"action": TradeAction.SLTP, "symbol": FX, "position_ticket": 1, "volume": Decimal(1)},
        {"action": TradeAction.REMOVE, "symbol": FX},
        {"action": TradeAction.REMOVE, "symbol": FX, "order_ticket": 1, "order_type": BrokerOrderType.SELL_LIMIT},
        {"action": TradeAction.DEAL, "symbol": FX, "order_type": BrokerOrderType.BUY, "volume": Decimal(0)},
        {"action": TradeAction.DEAL, "symbol": FX, "order_type": BrokerOrderType.BUY, "volume": Decimal("NaN")},
        {"action": TradeAction.DEAL, "symbol": FX, "order_type": BrokerOrderType.BUY, "volume": 1.0},
        {
            "action": TradeAction.DEAL,
            "symbol": FX,
            "order_type": BrokerOrderType.BUY,
            "volume": Decimal(1),
            "deviation_points": -1,
        },
        {
            "action": TradeAction.PENDING,
            "symbol": FX,
            "order_type": BrokerOrderType.SELL_STOP,
            "volume": Decimal(1),
            "price": Decimal(1),
            "time_policy": TimePolicy.SPECIFIED,
        },
        {
            "action": TradeAction.PENDING,
            "symbol": FX,
            "order_type": BrokerOrderType.SELL_STOP,
            "volume": Decimal(1),
            "price": Decimal(1),
            "expiration": 1_800_000_000,
        },
    ],
)
def test_malformed_requests_are_refused_at_construction(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="BrokerRequest"):
        BrokerRequest(**kwargs)  # type: ignore[arg-type]


def test_well_formed_requests() -> None:
    BrokerRequest(action=TradeAction.DEAL, symbol=FX, order_type=BrokerOrderType.SELL, volume=Decimal("0.01"))
    BrokerRequest(action=TradeAction.SLTP, symbol=FX, position_ticket=7, stop_loss=Decimal("1.07"))
    BrokerRequest(action=TradeAction.REMOVE, symbol=FX, order_ticket=8)
    BrokerRequest(
        action=TradeAction.PENDING,
        symbol=FX,
        order_type=BrokerOrderType.SELL_LIMIT,
        volume=Decimal("0.01"),
        price=Decimal("1.1"),
        time_policy=TimePolicy.SPECIFIED,
        expiration=1_800_000_000,
    )


def test_order_type_sides() -> None:
    buys = {t for t in BrokerOrderType if t.side.value == "BUY"}
    assert buys == {BrokerOrderType.BUY, BrokerOrderType.BUY_LIMIT, BrokerOrderType.BUY_STOP}
    assert {t for t in BrokerOrderType if t.is_market} == {BrokerOrderType.BUY, BrokerOrderType.SELL}


def test_retcode_interpretation() -> None:
    assert BrokerTradeResult(retcode=TradeRetcode.DONE).executed
    assert BrokerTradeResult(retcode=TradeRetcode.DONE_PARTIAL).executed
    assert BrokerTradeResult(retcode=TradeRetcode.PLACED).executed
    rejected = BrokerTradeResult(retcode=TradeRetcode.REQUOTE)
    assert not rejected.executed and not rejected.uncertain
    assert rejected.known_retcode is TradeRetcode.REQUOTE
    timeout = BrokerTradeResult(retcode=TradeRetcode.TIMEOUT)
    assert timeout.uncertain and not timeout.executed
    assert BrokerTradeResult(retcode=99999).known_retcode is None
    assert BrokerCheckResult(retcode=CHECK_OK, comment="", margin=Decimal(0), margin_free_after=Decimal(0)).ok
    assert not BrokerCheckResult(retcode=10019, comment="", margin=Decimal(0), margin_free_after=Decimal(0)).ok


def test_columns_must_have_equal_lengths() -> None:
    assert len(TickColumns(time_msc=(1,), bid=(Decimal(1),), ask=(Decimal(1),), flags=(0,))) == 1
    with pytest.raises(ValueError, match="colonnes"):
        TickColumns(time_msc=(1, 2), bid=(Decimal(1),), ask=(Decimal(1),), flags=(0,))
    with pytest.raises(ValueError, match="colonnes"):
        BarColumns(open_time=(1,))
    assert len(BarColumns()) == 0


def test_fake_broker_declares_simulated_origin() -> None:
    """Rien de ce que sert le faux terminal n'est une mesure XM (règle absolue 8)."""
    assert make_broker().data_origin is DataOrigin.SIMULATED


def test_every_known_retcode_has_exactly_one_outcome() -> None:
    """Liste fermée : un code est exécuté, refusé avec certitude, ou d'issue inconnue ; jamais deux à la fois."""
    assert EXECUTED_RETCODES.isdisjoint(REFUSED_RETCODES)
    uncertain = {c for c in TradeRetcode if classify_retcode(c) is SendOutcome.UNKNOWN}
    assert uncertain == {
        TradeRetcode.TIMEOUT,
        TradeRetcode.ERROR,
        TradeRetcode.CONNECTION,
        # texte n° 11 : une exécution a pu avoir lieu
        TradeRetcode.CANCEL,
        TradeRetcode.ORDER_CHANGED,
        TradeRetcode.POSITION_CLOSED,
        TradeRetcode.CLOSE_ORDER_EXIST,
        TradeRetcode.LOCKED,
    }
    assert set(TradeRetcode) == EXECUTED_RETCODES | REFUSED_RETCODES | uncertain


@pytest.mark.parametrize("retcode", [0, -1, 1, 10000, 10037, 10046, 99999])
def test_unlisted_retcodes_are_unknown_never_refused(retcode: int) -> None:
    """Dans le doute, l'issue est inconnue : réconciliation avant toute nouvelle tentative."""
    result = BrokerTradeResult(retcode=retcode)
    assert result.outcome is SendOutcome.UNKNOWN and result.uncertain and not result.executed


def test_disconnected_error_promises_certain_non_transmission() -> None:
    doc = BrokerDisconnectedError.__doc__ or ""
    assert "CERTAINEMENT PAS" in doc and "AVANT tout appel" in doc
    assert "inconnue" in (BrokerOutcomeUnknownError.__doc__ or "")
    assert not issubclass(BrokerOutcomeUnknownError, BrokerDisconnectedError)
    assert not issubclass(BrokerDisconnectedError, BrokerOutcomeUnknownError)
