"""C4 (SymbolSpec) et C5 (AccountSnapshot) : valeurs brutes MT5 conservées et décodées, modes non permis refusés."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from tests.factories import account, symbol_spec
from traderia.core.contracts import ExpirationMode, FillingMode, MarginMode, TradingMode, TradingSession, Weekday


def test_symbol_spec_decodes_mt5_flags() -> None:
    s = symbol_spec()
    assert s.filling_modes == (FillingMode.FOK, FillingMode.IOC)
    assert s.accepts_server_side_expiry and s.swap_triple_day is Weekday.WEDNESDAY


@pytest.mark.parametrize(
    "over",
    [
        {"filling_modes": ("FOK",)},  # drapeaux bruts = FOK + IOC
        {"execution_mode": "INSTANT"},
        {"expiration_modes": ("GTC",)},
        {"calc_mode": "FOREX"},
        {"swap_triple_day": "FRIDAY"},
    ],
)
def test_decoded_values_must_match_raw_values(over: dict[str, object]) -> None:
    with pytest.raises(ValidationError, match="ne correspond pas"):
        symbol_spec(**over)


def test_unknown_raw_codes_decode_to_unknown() -> None:
    assert symbol_spec(calc_mode_raw=99, calc_mode="UNKNOWN").calc_mode.value == "UNKNOWN"
    assert symbol_spec(execution_mode_raw=9, execution_mode="UNKNOWN").execution_mode.value == "UNKNOWN"


def test_symbol_without_specified_expiry_needs_system_side_cancellation() -> None:
    s = symbol_spec(expiration_flags_raw=1, expiration_modes=(ExpirationMode.GTC,))
    assert not s.accepts_server_side_expiry


def test_sessions_come_from_the_guardian_only() -> None:
    session = TradingSession(day=Weekday.MONDAY, start_minute=60, end_minute=1440)
    with pytest.raises(ValidationError, match="non collectées"):
        symbol_spec(trade_sessions=(session,))
    s = symbol_spec(sessions_source="MQL5_GUARDIAN", trade_sessions=(session,), quote_sessions=(session,))
    assert s.trade_sessions[0].end_minute == 1440
    with pytest.raises(ValidationError):
        TradingSession(day=Weekday.MONDAY, start_minute=600, end_minute=600)


def test_demo_hedging_account_with_algo_trading_has_no_blocking_reason() -> None:
    a = account()
    assert a.hedging and not a.mode_mismatch and a.blocking_reasons == ()


def test_contest_account_is_always_refused() -> None:
    a = account(trade_mode_raw=1, trade_mode_reported="CONTEST")
    assert {"ACCOUNT_CONTEST_REFUSED", "ACCOUNT_MODE_MISMATCH"} <= set(a.blocking_reasons)


def test_real_account_behind_a_demo_configuration_is_refused() -> None:
    a = account(trade_mode_raw=2, trade_mode_reported="REAL")
    assert {"ACCOUNT_MODE_MISMATCH", "REAL_TRADING_LOCKED"} <= set(a.blocking_reasons)


def test_real_configuration_is_locked_in_this_version() -> None:
    a = account(
        mode=TradingMode.REAL,
        trade_mode_raw=2,
        trade_mode_reported="REAL",
        data_origin="XM_REAL",
        account_ref="xm-real-test",
    )
    assert a.blocking_reasons == ("REAL_TRADING_LOCKED",)


def test_netting_and_unknown_modes_are_refused() -> None:
    netting = account(margin_mode_raw=0, margin_mode=MarginMode.RETAIL_NETTING)
    assert not netting.hedging and "MARGIN_MODE_NOT_ALLOWED" in netting.blocking_reasons
    unknown = account(trade_mode_raw=7, trade_mode_reported="UNKNOWN")
    assert "ACCOUNT_MODE_UNKNOWN" in unknown.blocking_reasons


@pytest.mark.parametrize(
    ("field", "reason"),
    [
        ("trade_allowed", "ACCOUNT_TRADE_DISABLED"),
        ("trade_expert", "ACCOUNT_EXPERT_TRADING_DISABLED"),
        ("terminal_trade_allowed", "TERMINAL_ALGO_TRADING_DISABLED"),
        ("terminal_connected", "TERMINAL_DISCONNECTED"),
    ],
)
def test_trading_permissions_are_checked(field: str, reason: str) -> None:
    assert account(**{field: False}).blocking_reasons == (reason,)


def test_reported_mode_must_match_raw_value() -> None:
    with pytest.raises(ValidationError, match="mode brut"):
        account(trade_mode_raw=2)
    with pytest.raises(ValidationError, match="mode brut"):
        account(margin_mode_raw=0)
