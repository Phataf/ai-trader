"""Première connexion au compte de DÉMO, en LECTURE SEULE (jalon 1.4). Préparé, jamais lancé sans l'accord du
propriétaire.

Lancement (Windows, terminal MT5 du compte installé, ``config/demo/accounts.yaml`` rempli, mot de passe saisi au
coffre-fort par ``traderia vault set <compte>.password``) :

    uv run pytest -m demo --demo-account xm-demo-a tests/demo/test_mt5_readonly.py

Ce que fait ce test : ``initialize`` avec le terminal du compte, vérification du compte (DÉMO, numéro, serveur,
devise, levier, couverture, stop-out), lecture du compte, du terminal, du catalogue de symboles et d'un dernier prix,
attestation de la lecture (même session, compte relu), puis ``shutdown``. Ce qu'il ne fait jamais : ``order_check``
ni ``order_send`` (adaptateur construit en lecture seule ; ``tests/unit/test_mt5_demo_guard.py`` interdit tout appel
d'envoi dans ce dossier), aucune modification du compte, aucun secret affiché.
"""

from __future__ import annotations

import pytest

from traderia.core.contracts.enums import DataOrigin
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.discovery import classify_asset
from traderia.mt5.official import is_official_module, load_official_module

pytestmark = [pytest.mark.demo, pytest.mark.windows]


def test_readonly_connection_to_the_demo_account(demo_broker: Mt5Broker, demo_account_ref: str) -> None:
    broker = demo_broker
    assert is_official_module(load_official_module())
    assert broker.official and broker.verified and not broker.trading_enabled
    assert broker.data_origin is DataOrigin.XM_DEMO

    epoch = broker.session_epoch
    assert broker.account_info().trade_mode_raw == 0  # DÉMO
    assert broker.terminal_info().connected

    names = broker.symbol_names()
    assert names, "catalogue vide"
    infos = [broker.symbol_info(n) for n in names[:50]]
    visible = [i for i in infos if i.visible]
    assert visible, "aucun symbole visible dans l'observation du marché"
    assert all(classify_asset(i) for i in infos)
    tick = broker.last_tick(visible[0].name)  # marché fermé : le tick peut être ancien, il n'en est rien déduit
    assert tick.time_msc > 0

    proof = broker.attest(epoch)  # la lecture entière s'est faite dans une seule session, compte relu et conforme
    assert proof.data_origin is DataOrigin.XM_DEMO and proof.account_ref == demo_account_ref
