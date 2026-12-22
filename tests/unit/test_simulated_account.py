"""Compte de session **simulé** : un nom ``sim-s01`` à ``sim-s99``, un numéro et un serveur fictifs que rien ne règle.

Le type des comptes XM ne change pas. Le connecteur XM refuse le type simulé, et la configuration des comptes XM refuse
le nom simulé : aucun des deux ne peut passer pour l'autre.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from tests.fake_broker_support import make_broker
from tests.mt5_support import demo_config, make_adapter
from tests.simulation_support import SESSION, session_account
from traderia.config.accounts import SIMULATED_SERVER, SimulatedAccountConfig, load_demo_accounts
from traderia.config.loading import ConfigError
from traderia.mt5.accounts import check_account

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(("name", "number"), [("sim-s01", 1), ("sim-s10", 10), ("sim-s99", 99)])
def test_a_session_account_takes_its_number_from_its_name(name: str, number: int) -> None:
    account = session_account(name)
    assert (account.account_ref, account.login, account.server, account.mode) == (
        name,
        number,
        SIMULATED_SERVER,
        "DEMO",
    )
    assert "simulation" in SIMULATED_SERVER.lower()


@pytest.mark.parametrize(
    "name",
    [
        "sim-s00",
        "sim-s1",
        "sim-s001",
        "sim-s100",
        "sim-fake",
        "sim-",
        "SIM-S01",
        "sim-s01\n",
        "sim-s٠١",
        "xm-demo-a",
        "xm-real-a",
        "xm-demo-sim-s01",
    ],
)
def test_no_other_name_is_a_session_account(name: str) -> None:
    with pytest.raises(ValidationError):
        session_account(name)


@pytest.mark.parametrize("field", ["login", "server", "terminal_path", "secret_ref"])
def test_nothing_of_the_fictitious_identity_can_be_set(field: str) -> None:
    with pytest.raises(ValidationError):
        session_account(SESSION, **{field: 1 if field == "login" else "x"})


def test_a_session_account_is_never_real() -> None:
    with pytest.raises(ValidationError):
        session_account(mode="REAL")


def test_the_xm_connector_refuses_a_session_account_by_its_type() -> None:
    simulated: Any = session_account()
    with pytest.raises(ConfigError, match="compte simulé"):
        make_adapter(config=simulated)


def test_a_session_account_is_not_an_xm_account() -> None:
    assert not isinstance(session_account(), type(demo_config()))
    assert not issubclass(SimulatedAccountConfig, type(demo_config()))


def test_the_xm_accounts_file_refuses_a_session_name(tmp_path: Path) -> None:
    entry = demo_config().model_dump() | {"account_ref": "sim-s01", "secret_ref": "sim-s01.password"}
    lines = "".join(f"    {name}: {value!r}\n" for name, value in entry.items()).replace("    ", "  - ", 1)
    path = tmp_path / "accounts.yaml"
    path.write_text("accounts:\n" + lines, encoding="utf-8")
    with pytest.raises(ValidationError, match="account_ref"):
        load_demo_accounts(path)


def test_the_account_check_reads_both_types_the_same_way() -> None:
    broker = make_broker()
    seen, terminal = broker.account_info(), broker.terminal_info()
    assert check_account(seen, terminal, demo_config()) == ()
    assert set(check_account(seen, terminal, session_account())) == {
        "ACCOUNT_LOGIN_MISMATCH",
        "ACCOUNT_SERVER_MISMATCH",
    }
