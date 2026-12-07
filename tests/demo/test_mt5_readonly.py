"""Première connexion au compte de DÉMO, en LECTURE SEULE (jalon 1.4). Préparé, jamais lancé sans l'accord du
propriétaire.

Lancement (Windows, terminal MT5 du compte installé, ``config/demo/accounts.yaml`` rempli, mot de passe saisi au
coffre-fort par ``traderia vault set <compte>.password``) :

    uv run pytest -m demo --demo-account xm-demo-a tests/demo/test_mt5_readonly.py

Ce que fait ce test : ``initialize`` avec le terminal du compte, vérification du compte (DÉMO, numéro, serveur,
devise, levier, couverture, stop-out), lecture du compte, du terminal, du catalogue de symboles, d'un dernier prix et
de l'horloge du serveur, puis ``shutdown``. Ce qu'il ne fait jamais : ``order_check`` ni ``order_send`` (adaptateur
construit en lecture seule ; ``tests/unit/test_mt5_demo_guard.py`` interdit tout appel d'envoi dans ce fichier),
aucune modification du compte, aucun secret affiché.
"""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from tests.mt5_support import policy
from traderia.core.contracts.enums import DataOrigin
from traderia.core.ports import ScopedSecretStore
from traderia.mt5.accounts import load_demo_accounts
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.discovery import classify_asset
from traderia.mt5.official import is_official_module, load_official_module
from traderia.mt5.rate_limit import RateLimiter
from traderia.mt5.server_clock import ServerClock
from traderia.vault import open_secret_store

pytestmark = [pytest.mark.demo, pytest.mark.windows]

ROOT = Path(__file__).resolve().parents[2]
ACCOUNTS = ROOT / "config" / "demo" / "accounts.yaml"


@pytest.fixture
def demo_broker(request: pytest.FixtureRequest) -> Iterator[Mt5Broker]:
    account_ref = str(request.config.getoption("--demo-account"))
    config = load_demo_accounts(ACCOUNTS)[account_ref].require_filled()
    module = load_official_module()
    limiter = RateLimiter(policy(), monotonic=time.monotonic, sleep=time.sleep)
    broker = Mt5Broker(module, config, limiter)  # lecture seule : trading_enabled reste à False
    _, store = open_secret_store("auto", Path(os.environ.get("TRADERIA_VAULT_DIR", "vault")))
    secrets = ScopedSecretStore(store, f"connector-{account_ref}", [f"{account_ref}."])
    broker.connect(config.login, config.server, secrets.get(config.secret_ref))
    try:
        yield broker
    finally:
        broker.disconnect()


def test_readonly_connection_to_the_demo_account(demo_broker: Mt5Broker, request: pytest.FixtureRequest) -> None:
    broker = demo_broker
    assert is_official_module(load_official_module())
    assert broker.official and broker.verified and not broker.trading_enabled
    assert broker.data_origin is DataOrigin.XM_DEMO

    assert broker.account_info().trade_mode_raw == 0  # DÉMO
    assert broker.terminal_info().connected

    names = broker.symbol_names()
    assert names, "catalogue vide"
    infos = [broker.symbol_info(n) for n in names[:50]]
    visible = [i for i in infos if i.visible]
    assert visible, "aucun symbole visible dans l'observation du marché"
    assert all(classify_asset(i) for i in infos)

    # Marché fermé : le tick peut être ancien et la mesure rejetée ; le décalage se mesure alors en séance.
    clock = ServerClock(str(request.config.getoption("--demo-account")))
    tick = broker.last_tick(visible[0].name)
    observation = clock.observe(tick.time_msc, datetime.now(UTC))
    if observation.accepted:
        assert observation.offset_seconds is not None
        assert observation.offset_seconds % 900 == 0
