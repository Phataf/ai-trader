"""Adaptateur MT5 sur le module simulé : vérification du compte, refus du réel, provenance, conversions, lecture
seule par défaut, codes de retour conservés, limites appliquées."""

from __future__ import annotations

import threading
from dataclasses import replace
from decimal import Decimal
from types import SimpleNamespace

import pytest

from tests.fake_broker_support import (
    COMMENT,
    FX,
    GOLD,
    LOGIN,
    MAGIC,
    PASSWORD,
    SERVER,
    START_SERVER_S,
    account,
    fx_symbol,
    gold_symbol,
    make_broker,
    market,
    quote,
)
from tests.mt5_support import ACCOUNT_REF, demo_config, make_adapter
from traderia.core.contracts.enums import DataOrigin, Side
from traderia.core.ports import (
    BrokerDisconnectedError,
    BrokerOrderType,
    BrokerSymbolError,
    SecretValue,
    TradeRetcode,
)
from traderia.mt5.adapter import TradingDisabledError, UnsupportedBrokerValueError, dec, order_from_mt5
from traderia.mt5.errors import (
    AccountVerificationError,
    AttestationError,
    ErrorKind,
    Mt5ConnectionError,
    Mt5Error,
    Mt5LastError,
    NotVerifiedError,
    WrongThreadError,
)
from traderia.mt5.fake_broker import ForceRetcode

pytestmark = pytest.mark.unit


def connected(**kwargs: object) -> tuple:  # type: ignore[type-arg]
    adapter, sim, time = make_adapter(**kwargs)  # type: ignore[arg-type]
    adapter.connect(LOGIN, SERVER, PASSWORD)
    return adapter, sim, time


# --------------------------------------------------------------------------------------------- vérification


def test_connect_verifies_the_demo_account_and_serves_simulated_origin() -> None:
    adapter, sim, _ = connected()
    assert adapter.session_open and adapter.verified
    assert adapter.data_origin is DataOrigin.SIMULATED  # module simulé : jamais une provenance XM
    args = sim.initialize_args[0]
    assert args["login"] == LOGIN and args["server"] == SERVER and args["password_received"]
    assert "password" not in args
    assert sim.calls[:3] == ["initialize", "account_info", "terminal_info"]
    assert args["portable"] is False  # installation générique de MetaQuotes


def test_a_portable_terminal_is_initialized_in_portable_mode() -> None:
    _, sim, _ = connected(config=demo_config(portable=True))
    assert sim.initialize_args[0]["portable"] is True


def test_unconfigured_account_is_refused_before_initialize() -> None:
    adapter, sim, _ = make_adapter()
    with pytest.raises(AccountVerificationError, match="ACCOUNT_NOT_CONFIGURED"):
        adapter.connect(LOGIN + 1, SERVER, PASSWORD)
    assert sim.calls == []  # aucun identifiant envoyé au terminal


def test_password_must_be_a_secret_value() -> None:
    adapter, _, _ = make_adapter()
    with pytest.raises(TypeError):
        adapter.connect(LOGIN, SERVER, "clear")  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("trade_mode", "reason"),
    [(2, "ACCOUNT_REAL_REFUSED"), (1, "ACCOUNT_CONTEST_REFUSED"), (7, "ACCOUNT_MODE_UNKNOWN")],
)
def test_non_demo_accounts_are_always_refused(trade_mode: int, reason: str) -> None:
    broker = make_broker(connect=False, account=account(trade_mode_raw=trade_mode))
    adapter, sim, _ = make_adapter(broker)
    with pytest.raises(AccountVerificationError, match=reason) as info:
        adapter.connect(LOGIN, SERVER, PASSWORD)
    assert info.value.kind is ErrorKind.PERMANENT
    assert not adapter.session_open and not adapter.verified
    assert sim.shutdown_count == 1  # session fermée aussitôt
    assert sim.calls[-1] == "shutdown"


@pytest.mark.parametrize(
    ("acc", "reason"),
    [
        ({"currency": "EUR"}, "ACCOUNT_CURRENCY_MISMATCH"),
        ({"leverage": 500}, "ACCOUNT_LEVERAGE_MISMATCH"),
        ({"margin_mode_raw": 0}, "MARGIN_MODE_NOT_ALLOWED"),
    ],
)
def test_account_characteristics_must_match_the_configuration(acc: dict[str, object], reason: str) -> None:
    broker = make_broker(connect=False, account=account(**acc))
    adapter, _, _ = make_adapter(broker)
    with pytest.raises(AccountVerificationError, match=reason):
        adapter.connect(LOGIN, SERVER, PASSWORD)


def test_stopout_in_money_is_refused() -> None:
    adapter, _, _ = make_adapter(stopout_mode=1)
    with pytest.raises(AccountVerificationError, match="STOPOUT_MODE_NOT_PERCENT"):
        adapter.connect(LOGIN, SERVER, PASSWORD)


def test_server_link_down_at_verification_is_refused() -> None:
    broker = make_broker(connect=False)
    adapter, sim, _ = make_adapter(broker)
    sim.fail_next("account_info", int(Mt5LastError.RES_E_INTERNAL_FAIL_RECEIVE))
    with pytest.raises(Mt5ConnectionError) as info:
        adapter.connect(LOGIN, SERVER, PASSWORD)
    assert info.value.kind is ErrorKind.TRANSIENT
    assert not adapter.session_open


@pytest.mark.parametrize(
    ("code", "kind"),
    [
        (Mt5LastError.RES_E_AUTH_FAILED, ErrorKind.PERMANENT),
        (Mt5LastError.RES_E_INVALID_VERSION, ErrorKind.PERMANENT),
        (Mt5LastError.RES_E_INTERNAL_FAIL_CONNECT, ErrorKind.TRANSIENT),
        (Mt5LastError.RES_E_INTERNAL_FAIL_TIMEOUT, ErrorKind.TRANSIENT),
        (-123456, ErrorKind.PERMANENT),  # code inconnu : jamais de boucle (H-MT5-04)
    ],
)
def test_initialize_failures_keep_the_code_and_its_kind(code: int, kind: ErrorKind) -> None:
    adapter, sim, _ = make_adapter()
    sim.refuse_initialize(int(code))
    with pytest.raises(Mt5ConnectionError) as info:
        adapter.connect(LOGIN, SERVER, PASSWORD)
    assert info.value.code == int(code)
    assert info.value.kind is kind
    assert sim.shutdown_count == 1


def test_requests_before_verification_are_refused() -> None:
    adapter, sim, _ = make_adapter()
    with pytest.raises(BrokerDisconnectedError):
        adapter.account_info()
    with pytest.raises(BrokerDisconnectedError):
        adapter.symbol_names()
    assert sim.calls == []


def test_unverified_official_origin_is_never_declared() -> None:
    adapter, _, _ = make_adapter()
    adapter._official = True  # simulation du paquet officiel avant vérification
    with pytest.raises(NotVerifiedError):
        _ = adapter.data_origin
    adapter.connect(LOGIN, SERVER, PASSWORD)
    assert adapter.data_origin is DataOrigin.XM_DEMO


def test_disconnect_closes_the_session() -> None:
    adapter, sim, _ = connected()
    adapter.disconnect()
    assert not adapter.session_open and sim.shutdown_count == 1
    with pytest.raises(BrokerDisconnectedError):
        adapter.positions()


# ----------------------------------------------------------------------------------------------- conversions


def test_account_and_terminal_round_trip_the_fake_values() -> None:
    adapter, sim, _ = connected()
    assert adapter.account_info() == sim.broker.account_info()
    assert adapter.terminal_info() == sim.broker.terminal_info()


def test_symbols_are_discovered_with_exact_characteristics() -> None:
    broker = make_broker(connect=False, symbols=(fx_symbol(), gold_symbol()))
    adapter, sim, _ = connected(broker=broker)
    assert adapter.symbol_names() == (FX, GOLD)
    for name in (FX, GOLD):
        assert adapter.symbol_info(name) == sim.broker.symbol_info(name)
    info = adapter.symbol_info(FX)
    assert info.point == Decimal("0.00001") and info.contract_size == Decimal(100000)


def test_unknown_symbol_is_a_symbol_error() -> None:
    adapter, _, _ = connected()
    with pytest.raises(BrokerSymbolError):
        adapter.symbol_info("NOPE")


def test_ticks_bars_and_server_time() -> None:
    broker = make_broker(connect=False)
    adapter, _, _ = connected(broker=broker)
    base = START_SERVER_S * 1000
    broker.replay(
        FX,
        [(base + 100, Decimal("1.10000"), Decimal("1.10010")), (base + 61_000, Decimal("1.10020"), Decimal("1.10030"))],
    )
    tick = adapter.last_tick(FX)
    assert tick.bid == Decimal("1.10020") and tick.time_msc == base + 61_000
    assert adapter.server_time() == (base + 61_000) // 1000
    ticks = adapter.ticks_range(FX, base, base + 61_000)
    assert ticks.time_msc == (base + 100,)
    assert adapter.ticks_range(FX, base, base + 61_001) == broker.ticks_range(FX, base, base + 61_001)
    bars = adapter.bars_range(FX, "M1", START_SERVER_S, START_SERVER_S + 120)
    assert bars == broker.bars_range(FX, "M1", START_SERVER_S, START_SERVER_S + 120)
    assert len(bars) == 2


def test_float_conversion_keeps_the_shortest_decimal() -> None:
    assert dec(1.10234) == Decimal("1.10234")
    assert dec(0.1 + 0.2) == Decimal("0.30000000000000004")  # aucune valeur inventée : on garde ce que MT5 donne


def test_positions_orders_and_deals_round_trip() -> None:
    broker = make_broker(connect=False)
    adapter, _, _ = connected(broker=broker, trading_enabled=True)
    quote(broker, "1.10000", "1.10010")
    result = adapter.send(market(BrokerOrderType.BUY, sl="1.09000"))
    assert result.executed
    assert adapter.positions() == broker.positions()
    assert adapter.positions(magic=MAGIC, comment=COMMENT)[0].side is Side.BUY
    assert adapter.positions(comment="other") == ()
    end = START_SERVER_S + 3600
    assert adapter.history_orders(START_SERVER_S, end) == broker.history_orders(START_SERVER_S, end)
    assert adapter.history_deals(START_SERVER_S, end) == broker.history_deals(START_SERVER_S, end)
    assert adapter.history_deals(START_SERVER_S, end, position_ticket=12345) == ()


def test_margin_calculation() -> None:
    broker = make_broker(connect=False)
    adapter, _, _ = connected(broker=broker)
    expected = broker.calc_margin(BrokerOrderType.BUY, FX, Decimal("0.10"), Decimal("1.1"))
    assert adapter.calc_margin(BrokerOrderType.BUY, FX, Decimal("0.10"), Decimal("1.1")) == expected


def test_unsupported_order_type_is_surfaced_not_ignored() -> None:
    raw = SimpleNamespace(  # stop-limit posé à la main depuis le terminal
        ticket=77,
        symbol=FX,
        type=6,
        state=1,
        volume_initial=0.01,
        volume_current=0.01,
        price_open=1.1,
        sl=0.0,
        tp=0.0,
        time_setup_msc=1,
        time_done_msc=0,
        type_time=0,
        time_expiration=0,
        type_filling=0,
        magic=0,
        comment="",
        position_id=0,
        reason=0,
    )
    with pytest.raises(UnsupportedBrokerValueError, match="77"):
        order_from_mt5(raw)


# ---------------------------------------------------------------------------------------- lecture seule et envoi


def test_read_only_adapter_never_checks_nor_sends() -> None:
    broker = make_broker(connect=False)
    adapter, sim, _ = connected(broker=broker)
    quote(broker, "1.10000", "1.10010")
    with pytest.raises(TradingDisabledError):
        adapter.check(market(BrokerOrderType.BUY))
    with pytest.raises(TradingDisabledError):
        adapter.send(market(BrokerOrderType.BUY))
    assert "order_send" not in sim.calls and "order_check" not in sim.calls
    assert broker.send_count == 0


def test_check_keeps_the_retcode_and_margin() -> None:
    broker = make_broker(connect=False)
    adapter, _, _ = connected(broker=broker, trading_enabled=True)
    quote(broker, "1.10000", "1.10010")
    ok = adapter.check(market(BrokerOrderType.BUY))
    assert ok.ok and ok.margin == broker.check(market(BrokerOrderType.BUY)).margin
    refused = adapter.check(market(BrokerOrderType.BUY, "0.001"))
    assert refused.retcode == int(TradeRetcode.INVALID_VOLUME)


def test_send_preserves_raw_retcode_and_comment() -> None:
    broker = make_broker(connect=False)
    adapter, _, _ = connected(broker=broker, trading_enabled=True)
    quote(broker, "1.10000", "1.10010")
    broker.script_send(ForceRetcode(TradeRetcode.REQUOTE, "Requote"))
    result = adapter.send(market(BrokerOrderType.BUY))
    assert result.retcode == int(TradeRetcode.REQUOTE) and result.comment == "Requote"
    assert not result.executed and not result.uncertain


def test_symbol_select_and_tickless_symbol() -> None:
    broker = make_broker(connect=False)
    adapter, sim, _ = connected(broker=broker)
    adapter.select_symbol(FX)
    assert "symbol_select" in sim.calls
    with pytest.raises(Mt5Error):
        adapter.select_symbol("NOPE")


def test_requests_wait_for_the_rate_limits() -> None:
    adapter, _, time = connected()
    time.sleeps.clear()
    for _ in range(5):
        adapter.positions()
    # INFO par terminal : 3,33/s, rafale 3, seaux vides au démarrage : jamais plus vite que le débit permis
    assert sum(time.sleeps) >= 4 / 3.33 - 1e-6


def test_transient_read_failure_marks_the_session_lost() -> None:
    adapter, sim, _ = connected()
    sim.fail_next("positions_get", int(Mt5LastError.RES_E_INTERNAL_FAIL_RECEIVE))
    with pytest.raises(Mt5Error) as info:
        adapter.positions()
    assert info.value.kind is ErrorKind.TRANSIENT and info.value.code == int(Mt5LastError.RES_E_INTERNAL_FAIL_RECEIVE)
    assert not adapter.session_open


def test_permanent_read_failure_keeps_the_session() -> None:
    adapter, sim, _ = connected()
    sim.fail_next("positions_get", int(Mt5LastError.RES_E_INVALID_PARAMS))
    with pytest.raises(Mt5Error):
        adapter.positions()
    assert adapter.session_open


def test_secret_value_is_not_kept_by_the_adapter() -> None:
    adapter, _, _ = connected()
    secret = PASSWORD.reveal()
    assert all(secret != v for v in vars(adapter).values() if isinstance(v, str))
    assert not any(isinstance(v, SecretValue) for v in vars(adapter).values())


def test_verified_account_config_values() -> None:
    config = demo_config()
    broker = make_broker(connect=False, account=replace(account(), leverage=config.expected_leverage))
    adapter, _, _ = make_adapter(broker, config=config)
    adapter.connect(LOGIN, SERVER, PASSWORD)
    assert adapter.verified


# ------------------------------------------------------------------------- attestation de provenance, fil unique


def test_attestation_covers_one_verified_session_and_the_current_account() -> None:
    adapter, sim, _ = make_adapter()
    adapter.connect(LOGIN, SERVER, PASSWORD)
    epoch = adapter.session_epoch
    assert epoch == 1
    proof = adapter.attest(epoch)
    assert proof.session_epoch == 1 and proof.account_ref == ACCOUNT_REF
    assert proof.data_origin is DataOrigin.SIMULATED  # module simulé : jamais XM, même vérifié
    adapter.mark_lost()
    with pytest.raises(AttestationError):
        adapter.attest(epoch)  # session tombée pendant la lecture
    adapter.connect(LOGIN, SERVER, PASSWORD)
    assert adapter.session_epoch == 2
    with pytest.raises(AttestationError):
        adapter.attest(epoch)  # lecture commencée sous une session antérieure
    with pytest.raises(AttestationError):
        adapter.attest(0)
    sim.account_override["login"] = LOGIN + 1  # compte changé à la main dans le terminal
    with pytest.raises(AttestationError):
        adapter.attest(adapter.session_epoch)
    assert not adapter.session_open  # session fermée aussitôt


def test_attestation_refuses_a_terminal_switched_to_a_real_account() -> None:
    adapter, sim, _ = make_adapter()
    adapter.connect(LOGIN, SERVER, PASSWORD)
    sim.account_override["trade_mode"] = 2  # ACCOUNT_TRADE_MODE_REAL
    with pytest.raises(AttestationError):
        adapter.attest(adapter.session_epoch)
    assert not adapter.session_open


def test_calls_from_another_thread_are_refused() -> None:
    adapter, _, _ = make_adapter()
    adapter.connect(LOGIN, SERVER, PASSWORD)
    errors: list[BaseException] = []

    def bind() -> None:
        adapter.bind_call_thread()

    thread = threading.Thread(target=bind)
    thread.start()
    thread.join()
    for call in (adapter.account_info, lambda: adapter.symbol_info(FX), adapter.disconnect):
        try:
            call()
        except WrongThreadError as exc:
            errors.append(exc)
    assert len(errors) == 3
