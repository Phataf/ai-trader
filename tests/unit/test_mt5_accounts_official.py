"""Configuration des comptes de démo (réel refusé dès le chargement) et identité du paquet officiel MetaTrader5."""

from __future__ import annotations

import shutil
import subprocess
import sys
import types
from dataclasses import replace
from pathlib import Path

import pytest
from pydantic import ValidationError

from tests.fake_broker_support import make_broker
from tests.mt5_simulator import SimulatedMt5
from tests.mt5_support import demo_config
from traderia.config.loading import ConfigError
from traderia.core.contracts.enums import Approach
from traderia.mt5.accounts import blocking_for_orders, check_account, load_demo_accounts
from traderia.mt5.adapter import ACCOUNT_STOPOUT_MODE_PERCENT, COPY_TICKS_ALL, TIMEFRAME_CODES
from traderia.mt5.errors import ErrorKind, Mt5Error, Mt5LastError, classify_error
from traderia.mt5.official import is_official_module, load_official_module

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "config" / "demo" / "accounts.example.yaml"


def test_example_configuration_loads_and_is_not_filled() -> None:
    accounts = load_demo_accounts(EXAMPLE)
    assert set(accounts) == {"xm-demo-a", "xm-demo-b", "xm-demo-c", "xm-demo-r", "xm-demo-lab"}
    a = accounts["xm-demo-a"]
    assert not a.is_filled and a.secret_ref == "xm-demo-a.password"
    with pytest.raises(ConfigError, match="à renseigner"):
        a.require_filled()


def test_the_acceptance_account_has_its_own_unfilled_entry() -> None:
    r = load_demo_accounts(EXAMPLE)["xm-demo-r"]
    assert r.approach == Approach.ACCEPTANCE_TEST and not r.is_filled
    assert r.portable and r.terminal_path == r"C:\TraderIA\terminals\xm-demo-r\terminal64.exe"


def write(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "accounts.yaml"
    path.write_text(body, encoding="utf-8")
    return path


ENTRY = """  - account_ref: xm-demo-a
    mode: {mode}
    approach: DETERMINISTIC
    login: 1
    server: "S"
    terminal_path: 'C:\\t\\terminal64.exe'
    account_type: ULTRA_LOW_MICRO
    expected_currency: USD
    expected_leverage: 1000
    secret_ref: {secret}
"""


def test_real_mode_is_refused_at_load(tmp_path: Path) -> None:
    path = write(tmp_path, "accounts:\n" + ENTRY.format(mode="REAL", secret="xm-demo-a.password"))
    with pytest.raises(ConfigError, match="démo"):
        load_demo_accounts(path)


def test_duplicate_and_bad_secret_ref_are_refused(tmp_path: Path) -> None:
    entry = ENTRY.format(mode="DEMO", secret="xm-demo-a.password")
    with pytest.raises(ConfigError, match="double"):
        load_demo_accounts(write(tmp_path, "accounts:\n" + entry + entry))
    with pytest.raises(ValidationError, match="secret_ref"):
        load_demo_accounts(write(tmp_path, "accounts:\n" + ENTRY.format(mode="DEMO", secret="other.password")))
    with pytest.raises(ConfigError, match="accounts"):
        load_demo_accounts(write(tmp_path, "accounts: 3\n"))


def test_account_ref_must_name_a_demo_account() -> None:
    with pytest.raises(ValidationError):
        demo_config(account_ref="xm-real-a", secret_ref="xm-real-a.password")


def test_error_classification() -> None:
    assert classify_error(int(Mt5LastError.RES_E_INTERNAL_FAIL_TIMEOUT)) is ErrorKind.TRANSIENT
    assert classify_error(int(Mt5LastError.RES_E_AUTH_FAILED)) is ErrorKind.PERMANENT
    assert classify_error(-999) is ErrorKind.PERMANENT
    error = Mt5Error("positions_get", -10002)
    assert error.code == -10002 and error.kind is ErrorKind.TRANSIENT and "positions_get" in str(error)


def test_simulated_module_is_never_official(monkeypatch: pytest.MonkeyPatch) -> None:
    sim = SimulatedMt5(make_broker(connect=False))
    assert not is_official_module(sim)
    impostor = types.ModuleType("MetaTrader5")
    impostor.__file__ = __file__
    monkeypatch.setitem(sys.modules, "MetaTrader5", impostor)
    assert not is_official_module(impostor)  # enregistré sous le bon nom, mais hors de la distribution officielle
    nameless = types.ModuleType("other")
    assert not is_official_module(nameless)


@pytest.mark.windows
def test_official_package_identity_and_constants() -> None:
    module = load_official_module()  # import seulement : aucune connexion
    assert is_official_module(module)
    assert module.COPY_TICKS_ALL == COPY_TICKS_ALL
    assert module.ACCOUNT_STOPOUT_MODE_PERCENT == ACCOUNT_STOPOUT_MODE_PERCENT
    assert module.ACCOUNT_TRADE_MODE_DEMO == 0
    assert module.ACCOUNT_TRADE_MODE_REAL == 2
    for name, code in TIMEFRAME_CODES.items():
        assert getattr(module, f"TIMEFRAME_{name}") == code
    assert module.POSITION_TYPE_BUY == 0


def test_identity_mismatches_and_trading_blockers() -> None:
    broker = make_broker()
    acc, term = broker.account_info(), broker.terminal_info()
    config = demo_config()
    assert check_account(acc, term, config) == ()
    other = replace(acc, login=acc.login + 1, server="Other")
    assert check_account(other, replace(term, connected=False), config) == (
        "ACCOUNT_LOGIN_MISMATCH",
        "ACCOUNT_SERVER_MISMATCH",
        "TERMINAL_DISCONNECTED",
    )
    assert blocking_for_orders(acc, term) == ()
    blocked = replace(acc, trade_allowed=False, trade_expert=False)
    assert blocking_for_orders(blocked, replace(term, trade_allowed=False)) == (
        "ACCOUNT_TRADE_DISABLED",
        "ACCOUNT_EXPERT_TRADING_DISABLED",
        "TERMINAL_ALGO_TRADING_DISABLED",
    )


def _ignored(relative: str) -> bool:
    git = shutil.which("git")
    if git is None or not (ROOT / ".git").exists():
        pytest.skip("git indisponible")
    result = subprocess.run([git, "check-ignore", "-q", relative], cwd=ROOT, check=False)  # noqa: S603
    return result.returncode == 0


def test_filled_demo_accounts_file_never_enters_the_repository() -> None:
    # Dépôt public : le numéro et le serveur d'un compte identifient le propriétaire, même sans secret.
    assert _ignored("config/demo/accounts.yaml")
    assert not _ignored("config/demo/accounts.example.yaml")
