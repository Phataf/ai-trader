"""Outillage des tests en DÉMO (lecture seule) : adaptateur sur le paquet officiel, compte de démo configuré localement,
mot de passe lu au coffre-fort. Rien ne s'y lance sans ``-m demo --demo-account xm-demo-...`` (``tests/conftest.py``)
et sans l'accord du propriétaire pour la première connexion."""

from __future__ import annotations

import os
import socket
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from tests.mt5_support import policy
from traderia.core.ports import ScopedSecretStore
from traderia.mt5.accounts import load_demo_accounts
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.official import load_official_module
from traderia.mt5.rate_limit import RateLimiter
from traderia.vault import open_secret_store

ROOT = Path(__file__).resolve().parents[2]
ACCOUNTS = ROOT / "config" / "demo" / "accounts.yaml"
REPORTS = ROOT / "var" / "experiments"  # hors dépôt (.gitignore : var/)
MT5_MCP_PORTS = (22345, 22346)
"""Serveurs MCP intégrés de MetaEditor (22345) et du terminal (22346) : ils exposent le passage d'ordres et les données
du compte hors de la chaîne TradeIntent -> Risk -> Compliance -> OrderCommand signée. Ils doivent être éteints."""


def listening_mcp_ports(host: str = "127.0.0.1", timeout_seconds: float = 0.5) -> tuple[int, ...]:
    """Ports MCP de MetaTrader sur lesquels quelque chose écoute (simple tentative de connexion TCP locale)."""
    found = []
    for port in MT5_MCP_PORTS:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(timeout_seconds)
            if probe.connect_ex((host, port)) == 0:
                found.append(port)
    return tuple(found)


def require_mcp_servers_off() -> None:
    """Précondition de tout test en démo : aucun serveur MCP de MetaTrader n'écoute (prérequis de la coordination)."""
    open_ports = listening_mcp_ports()
    if open_ports:
        pytest.fail(
            f"serveur MCP de MetaTrader actif sur 127.0.0.1:{open_ports} : chemin d'ordres hors du contrôle. "
            "Désactiver « Enable internal server » (Outils > Options > MCP) dans le terminal et MetaEditor, "
            "puis relancer."
        )


@pytest.fixture(autouse=True)
def mt5_mcp_servers_disabled() -> None:
    require_mcp_servers_off()


@pytest.fixture
def demo_account_ref(request: pytest.FixtureRequest) -> str:
    return str(request.config.getoption("--demo-account"))


@pytest.fixture
def demo_broker(demo_account_ref: str) -> Iterator[Mt5Broker]:
    config = load_demo_accounts(ACCOUNTS)[demo_account_ref].require_filled()
    module = load_official_module()
    limiter = RateLimiter(policy(), monotonic=time.monotonic, sleep=time.sleep)
    broker = Mt5Broker(module, config, limiter)  # lecture seule : le trading reste désactivé
    _, store = open_secret_store("auto", Path(os.environ.get("TRADERIA_VAULT_DIR", "vault")))
    secrets = ScopedSecretStore(store, f"connector-{demo_account_ref}", [f"{demo_account_ref}."])
    broker.connect(config.login, config.server, secrets.get(config.secret_ref))
    try:
        yield broker
    finally:
        broker.disconnect()
