"""Première connexion au compte de DÉMO A, en LECTURE SEULE et BORNÉE (jalons 1.4 et 1.5). Préparée, jamais lancée sans
le feu vert explicite de la coordination citant l'accord du propriétaire.

    uv run pytest -m demo --demo-account xm-demo-a tests/demo/test_mt5_readonly.py -p no:cacheprovider --no-cov

Périmètre (décision du propriétaire du 2026-12-08), dans UNE session vérifiée, sans reprise en boucle :

1. identité et mode du compte sous son alias (jamais le numéro ni le nom du titulaire) : démo, serveur, devise, levier
   comparé à la valeur attendue de ``config/demo/accounts.yaml`` (écart : arrêt, jamais de correction), mode de marge,
   niveaux d'appel et de stop-out, droits (trading du compte, experts, ordres en attente au plus) ; droits de
   négociation actifs juste après ``account_info`` (mot de passe maître probable) : arrêt avant toute autre lecture ;
   sinon deux faits distincts, droits de négociation inactifs constatés et mode d'authentification non prouvé par
   l'API, déclaré par le propriétaire (``tests/demo/readonly_preflight.py``) ; type de compte
   (Ultra Low ou Standard) : non exposé par le paquet Python, rapporté comme NON VÉRIFIABLE ;
2. terminal, lu EN PREMIER : version, liaison ; bouton « Algo Trading » relevé, jamais modifié, et arrêt s'il est
   actif (précondition du propriétaire) ;
3. état zéro position et zéro ordre en attente : toute position ou tout ordre est une divergence, arrêt prudent ;
4. catalogue : nombre de symboles ; caractéristiques brutes d'au plus 50 symboles (dans l'ordre du terminal) ; dernier
   prix des seuls symboles déjà visibles dans l'observation du marché (aucun ``select_symbol`` : rien n'est modifié dans
   le terminal) ;
5. attestation : la lecture entière s'est faite dans la même session, compte relu et conforme ; sinon (reconnexion,
   changement de compte, provenance incertaine) : échec, arrêt prudent, aucune nouvelle tentative.

Journal AVANT chaque appel (``var/experiments/readonly-<compte>-<horodatage>.jsonl``, opération et heure, jamais de
valeur sensible), puis rapport JSON anonymisé : mesures et incertitudes. Débits : limiteur local sur la politique de
``config/compliance.yaml`` ; le budget partagé PostgreSQL (migration 0007) est appliqué à la base du poste mais ni
branché ni alimenté (accord de la coordination du 2026-12-08 pour cette première lecture à un seul terminal). Jamais
``order_check`` ni ``order_send`` (garde ``tests/unit/test_mt5_demo_guard.py``), aucune modification du compte ni de
sa configuration, aucun secret lu ou rapporté. Le test d'horodatage borné (``test_mt5_timestamps.py``) suit.
"""

from __future__ import annotations

import json
import os
from collections import Counter
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from tests.demo.conftest import ACCOUNTS, REPORTS
from tests.demo.readonly_preflight import preflight
from traderia.core.contracts.enums import DataOrigin
from traderia.core.ports import BrokerSymbolError, BrokerSymbolInfo
from traderia.mt5.accounts import load_demo_accounts
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.discovery import classify_asset
from traderia.mt5.official import is_official_module, load_official_module

pytestmark = [pytest.mark.demo, pytest.mark.windows]

MAX_SYMBOLS = 50
SPEC_FIELDS = (
    "path",
    "currency_base",
    "currency_profit",
    "currency_margin",
    "digits",
    "point",
    "contract_size",
    "tick_size",
    "tick_value",
    "volume_min",
    "volume_max",
    "volume_step",
    "stops_level_points",
    "freeze_level_points",
    "trade_mode",
    "execution_mode_raw",
    "filling_flags_raw",
    "calc_mode_raw",
    "spread_points",
    "spread_floating",
    "swap_long",
    "swap_short",
    "swap_mode",
    "swap_rollover3days_raw",
    "visible",
)


class CallJournal:
    """Une ligne par appel, écrite et forcée sur disque AVANT l'appel, puis son issue (type d'erreur seulement)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.calls = 0

    def _append(self, entry: dict[str, Any]) -> None:
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")
            handle.flush()
            os.fsync(handle.fileno())

    def __call__[R](self, operation: str, fn: Callable[[], R]) -> R:
        self.calls += 1
        self._append({"seq": self.calls, "op": operation, "before_utc": datetime.now(UTC).isoformat()})
        try:
            result = fn()
        except Exception as exc:
            self._append({"seq": self.calls, "outcome": type(exc).__name__})
            raise
        self._append({"seq": self.calls, "outcome": "ok"})
        return result


@pytest.fixture
def journal(demo_account_ref: str) -> Iterator[CallJournal]:
    REPORTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    yield CallJournal(REPORTS / f"readonly-{demo_account_ref}-{stamp}.jsonl")


def _plain(value: object) -> object:
    return str(value) if isinstance(value, Decimal) else value


def _spec(info: BrokerSymbolInfo) -> dict[str, Any]:
    return {"asset_class": str(classify_asset(info))} | {f: _plain(getattr(info, f)) for f in SPEC_FIELDS}


def test_bounded_readonly_first_connection(demo_broker: Mt5Broker, demo_account_ref: str, journal: CallJournal) -> None:
    broker = demo_broker
    assert is_official_module(load_official_module())
    assert broker.official and broker.verified and not broker.trading_enabled
    assert broker.data_origin is DataOrigin.XM_DEMO
    epoch = broker.session_epoch
    uncertainties: list[str] = [
        "type de compte (Ultra Low ou Standard) : non exposé par le paquet Python, non vérifié",
        "horaires de négociation : non exposés par le paquet Python (H-SYM-01)",
        "dernier prix d'un marché fermé : peut être ancien, rien n'en est déduit",
        "débits : limiteur local (politique de config/compliance.yaml) ; budget partagé PostgreSQL (0007) appliqué "
        "à la base du poste mais ni branché ni alimenté pour cette première lecture à un seul terminal",
    ]

    expected = load_demo_accounts(ACCOUNTS)[demo_account_ref]
    checked = preflight(broker, expected, journal)  # terminal, droits de négociation, démo, levier, serveur
    terminal, account = checked.terminal, checked.account
    if account.trade_expert:
        uncertainties.append("trade_expert vrai : droit accordé par le serveur au compte, pas un réglage du terminal")

    positions = journal("positions_get", broker.positions)
    orders = journal("orders_get", broker.open_orders)
    assert not positions and not orders, "divergence : positions ou ordres présents sur un compte attendu vide : arrêt"

    names = journal("symbols_get", broker.symbol_names)
    assert names, "catalogue vide : arrêt"
    specs: dict[str, Any] = {}
    prices: dict[str, Any] = {}
    for name in names[:MAX_SYMBOLS]:
        try:
            info = journal(f"symbol_info:{name}", partial(broker.symbol_info, name))
        except BrokerSymbolError as exc:
            specs[name] = {"error": type(exc).__name__}
            continue
        specs[name] = _spec(info)
        if info.visible:
            try:
                tick = journal(f"symbol_info_tick:{name}", partial(broker.last_tick, name))
                prices[name] = {"time_msc_raw": tick.time_msc, "bid": str(tick.bid), "ask": str(tick.ask)}
            except BrokerSymbolError as exc:
                prices[name] = {"error": type(exc).__name__}

    proof = journal("attest", partial(broker.attest, epoch))  # même session, compte relu : sinon échec, aucune reprise
    assert proof.data_origin is DataOrigin.XM_DEMO and proof.account_ref == demo_account_ref

    suffixes = Counter(n[len(n.rstrip("#.-_+")) :] or "-" for n in names)
    report = {
        "experiment": "readonly-first-connection",
        "account_ref": demo_account_ref,  # alias, jamais le numéro
        "run_at_utc": datetime.now(UTC).isoformat(),
        "data_origin": str(proof.data_origin),
        "session_epoch_unchanged": proof.session_epoch == epoch,
        "terminal_calls": journal.calls,
        "account": {
            "demo": account.trade_mode_raw == 0,
            "server": account.server,
            "currency": account.currency,
            "leverage": account.leverage,
            "leverage_matches_expected": account.leverage == expected.expected_leverage,
            "margin_mode_raw": account.margin_mode_raw,
            "margin_so_call_pct": str(account.margin_so_call_pct),
            "margin_so_so_pct": str(account.margin_so_so_pct),
            "balance": str(account.balance),
            "equity": str(account.equity),
            "rights": {
                "trade_allowed": account.trade_allowed,
                "trade_expert": account.trade_expert,
                "limit_orders": account.limit_orders,
            },
            "account_type": "NOT_VERIFIABLE_BY_API",
            "trading_capacity": checked.trading_capacity,
            "authentication_mode": checked.authentication_mode,
        },
        "terminal": {"build": terminal.build, "connected": terminal.connected, "algo_trading": terminal.trade_allowed},
        "positions": len(positions),
        "open_orders": len(orders),
        "catalogue": {"symbols": len(names), "name_suffixes": dict(suffixes), "specs_read": len(specs)},
        "specs": specs,
        "last_prices_of_visible_symbols": prices,
        "uncertainties": uncertainties,
    }
    path = journal.path.with_suffix(".json")
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")
