"""Outillage des tests en DÉMO (lecture seule) : adaptateur sur le paquet officiel, compte de démo configuré localement,
mot de passe lu au coffre-fort. Rien ne s'y lance sans ``-m demo --demo-account xm-demo-...`` (``tests/conftest.py``)
et sans l'accord du propriétaire pour la première connexion."""

from __future__ import annotations

import os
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
