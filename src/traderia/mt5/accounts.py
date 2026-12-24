"""Vérification de l'identité d'un compte de démo par le connecteur (ADR 0003, 0006, 0026).

La configuration (``config/demo/accounts.yaml``) se lit dans ``traderia.config.accounts`` : le connecteur et le service
de contrôle partagent la même définition d'une entrée valide.

``check_account`` compare ce que le terminal rapporte à cette configuration, juste après ``initialize`` et avant toute
autre requête ; au moindre écart, la session est fermée.
"""

from __future__ import annotations

from traderia.config.accounts import DemoAccountConfig, SimulatedAccountConfig, load_demo_accounts
from traderia.core.contracts.account import ALLOWED_MARGIN_MODES, MARGIN_MODE_BY_RAW, TRADE_MODE_BY_RAW
from traderia.core.contracts.enums import MarginMode, ReportedTradeMode
from traderia.core.ports import BrokerAccountInfo, BrokerTerminalInfo

__all__ = ["DemoAccountConfig", "blocking_for_orders", "check_account", "load_demo_accounts"]


def check_account(
    account: BrokerAccountInfo, terminal: BrokerTerminalInfo, expected: DemoAccountConfig | SimulatedAccountConfig
) -> tuple[str, ...]:
    """Raisons de refuser la session (vide : compte conforme). Le compte réel est toujours refusé."""
    reasons: list[str] = []
    reported = TRADE_MODE_BY_RAW.get(account.trade_mode_raw, ReportedTradeMode.UNKNOWN)
    if reported is ReportedTradeMode.REAL:
        reasons.append("ACCOUNT_REAL_REFUSED")
    elif reported is ReportedTradeMode.CONTEST:
        reasons.append("ACCOUNT_CONTEST_REFUSED")
    elif reported is not ReportedTradeMode.DEMO:
        reasons.append("ACCOUNT_MODE_UNKNOWN")
    if account.login != expected.login:
        reasons.append("ACCOUNT_LOGIN_MISMATCH")
    if account.server != expected.server:
        reasons.append("ACCOUNT_SERVER_MISMATCH")
    if account.currency != expected.expected_currency:
        reasons.append("ACCOUNT_CURRENCY_MISMATCH")
    if account.leverage != expected.expected_leverage:
        reasons.append("ACCOUNT_LEVERAGE_MISMATCH")
    if MARGIN_MODE_BY_RAW.get(account.margin_mode_raw, MarginMode.UNKNOWN) not in ALLOWED_MARGIN_MODES:
        reasons.append("MARGIN_MODE_NOT_ALLOWED")
    if not terminal.connected:
        reasons.append("TERMINAL_DISCONNECTED")
    return tuple(reasons)


def blocking_for_orders(account: BrokerAccountInfo, terminal: BrokerTerminalInfo) -> tuple[str, ...]:
    """Raisons, hors identité, d'interdire tout ordre sur un compte vérifié (trading désactivé)."""
    reasons: list[str] = []
    if not account.trade_allowed:
        reasons.append("ACCOUNT_TRADE_DISABLED")
    if not account.trade_expert:
        reasons.append("ACCOUNT_EXPERT_TRADING_DISABLED")
    if not terminal.trade_allowed:
        reasons.append("TERMINAL_ALGO_TRADING_DISABLED")
    return tuple(reasons)
