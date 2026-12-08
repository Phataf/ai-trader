"""Configuration des comptes de démo du connecteur et vérification de leur identité (ADR 0003, 0006, 0026).

La configuration (``config/demo/accounts.yaml``, sans secret) nomme le compte, le numéro et le serveur (non secrets),
le terminal portable, la devise et le levier attendus, et l'entrée du coffre-fort. Elle ne peut décrire qu'un compte
de DÉMO : le mode réel est refusé dès le chargement, quelle que soit la configuration (double verrou, ADR 0026).

``check_account`` compare ce que le terminal rapporte à cette configuration, juste après ``initialize`` et avant toute
autre requête ; au moindre écart, la session est fermée.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from traderia.config.loading import ConfigError, read_yaml
from traderia.core.contracts.account import ALLOWED_MARGIN_MODES, MARGIN_MODE_BY_RAW, TRADE_MODE_BY_RAW
from traderia.core.contracts.enums import MarginMode, ReportedTradeMode
from traderia.core.ports import BrokerAccountInfo, BrokerTerminalInfo

DEMO_ACCOUNT_PREFIX: Final = "xm-demo-"


class DemoAccountConfig(BaseModel):
    """Un compte de démo. ``login`` et ``server`` à zéro et vides : modèle non rempli (fichier d'exemple)."""

    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=True)

    account_ref: Annotated[str, Field(pattern=r"^xm-demo-[a-z0-9][a-z0-9\-]*$", max_length=40)]
    mode: Literal["DEMO"]
    approach: str
    login: Annotated[int, Field(ge=0)]
    server: Annotated[str, Field(max_length=64)]
    terminal_path: Annotated[str, Field(min_length=1, max_length=260)]
    portable: bool = False  # terminal installé en mode portable (données à côté de terminal64.exe)
    account_type: str
    expected_currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    expected_leverage: Annotated[int, Field(gt=0)]
    secret_ref: str

    @model_validator(mode="after")
    def _coherence(self) -> DemoAccountConfig:
        if self.secret_ref != f"{self.account_ref}.password":
            raise ValueError("secret_ref doit être <account_ref>.password (coffre-fort cloisonné par compte)")
        return self

    @property
    def is_filled(self) -> bool:
        return self.login > 0 and bool(self.server)

    def require_filled(self) -> DemoAccountConfig:
        if not self.is_filled:
            raise ConfigError(f"{self.account_ref} : numéro et serveur du compte de démo à renseigner")
        return self


def load_demo_accounts(path: Path) -> dict[str, DemoAccountConfig]:
    """Charge ``accounts:`` ; refuse un compte réel, un doublon ou un champ inconnu."""
    data = read_yaml(path)
    entries = data.get("accounts")
    if not isinstance(entries, list):
        raise ConfigError(f"{path.name} : liste 'accounts' attendue")
    accounts: dict[str, DemoAccountConfig] = {}
    for entry in entries:
        if isinstance(entry, dict) and entry.get("mode") != "DEMO":
            raise ConfigError(f"{path.name} : seuls des comptes de démo sont admis (mode réel verrouillé, ADR 0026)")
        account = DemoAccountConfig.model_validate(entry)
        if account.account_ref in accounts:
            raise ConfigError(f"{path.name} : compte {account.account_ref} en double")
        accounts[account.account_ref] = account
    return accounts


def check_account(
    account: BrokerAccountInfo, terminal: BrokerTerminalInfo, expected: DemoAccountConfig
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
