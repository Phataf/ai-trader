"""Relevé en DÉMO, LECTURE SEULE : caractéristiques réelles du compte et des instruments pilotes chez XM (jalon 1.5).
Préparé, jamais lancé sans le feu vert de la coordination citant l'accord du propriétaire.

    uv run pytest -m demo --demo-account xm-demo-a tests/demo/test_mt5_facts.py -p no:cacheprovider --no-cov

Ce que fait le relevé, sans aucun ordre ni vérification d'ordre (garde ``tests/unit/test_mt5_demo_guard.py``) :

1. compte : mode (démo), devise, levier, mode de marge, niveaux d'appel de marge et de stop-out, nombre maximal
   d'ordres en attente ; JAMAIS le numéro du compte ni le nom du titulaire ;
2. catalogue : nombre de symboles, répartition par classe d'actifs ;
3. instruments pilotes (EURUSD, XAUUSD, US500, résolus d'après les noms réels du compte) : caractéristiques brutes et
   décodées (taille du contrat, volumes minimal, maximal et pas, spread, swaps, modes d'exécution, de remplissage,
   d'expiration, niveaux de stop et de gel), dernier tick, marge d'un lot minimal (``order_calc_margin`` : calcul, pas
   un ordre) ;
4. profondeur de l'historique : lectures BORNÉES (une journée de barres M1, une minute de ticks) à des âges croissants ;
   jamais un téléchargement d'intervalle long.

Rapport JSON dans ``var/experiments/`` (hors dépôt). Les horaires de négociation ne sont pas exposés par le paquet
Python (hypothèse H-SYM-01, gardien MQL5) : le rapport le dit au lieu de les deviner.
"""

from __future__ import annotations

import json
from collections import Counter
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from tests.demo.conftest import REPORTS
from traderia.core.contracts.market import (
    CALC_MODE_BY_RAW,
    EXECUTION_MODE_BY_RAW,
    EXPIRATION_FLAGS,
    FILLING_FLAGS,
    WEEKDAY_BY_RAW,
    decode_flags,
)
from traderia.core.ports import BrokerOrderType, BrokerSymbolError, BrokerSymbolInfo
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.discovery import classify_asset

pytestmark = [pytest.mark.demo, pytest.mark.windows]

PILOT = ("EURUSD", "XAUUSD", "US500")
BAR_AGES_DAYS = (1, 7, 30, 90, 180, 365)
TICK_AGES_DAYS = (1, 7, 30, 90)
CLASSIFIED = 200  # appels symbol_info bornés : la répartition complète attend la découverte du collecteur


def _resolve(names: tuple[str, ...], logical: str) -> list[str]:
    exact = [n for n in names if n == logical]
    return exact or sorted(n for n in names if n.upper().startswith(logical))[:5]


def _plain(value: object) -> object:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, tuple):
        return [_plain(v) for v in value]
    return value


def _symbol(info: BrokerSymbolInfo) -> dict[str, Any]:
    raw = {field: _plain(getattr(info, field)) for field in info.__dataclass_fields__}
    raw["decoded"] = {
        "asset_class": str(classify_asset(info)),
        "execution_mode": str(EXECUTION_MODE_BY_RAW.get(info.execution_mode_raw)),
        "filling_modes": [str(m) for m in decode_flags(info.filling_flags_raw, FILLING_FLAGS)],
        "expiration_modes": [str(m) for m in decode_flags(info.expiration_flags_raw, EXPIRATION_FLAGS)],
        "calc_mode": str(CALC_MODE_BY_RAW.get(info.calc_mode_raw)),
        "swap_triple_day": str(WEEKDAY_BY_RAW.get(info.swap_rollover3days_raw)),
    }
    return raw


def _depth(broker: Mt5Broker, symbol: str, now_s: int) -> dict[str, Any]:
    bars: dict[str, int] = {}
    ticks: dict[str, int] = {}
    for days in BAR_AGES_DAYS:
        start = now_s - days * 86_400
        bars[str(days)] = len(broker.bars_range(symbol, "M1", start, start + 86_400))
    for days in TICK_AGES_DAYS:
        start = (now_s - days * 86_400) * 1000
        ticks[str(days)] = len(broker.ticks_range(symbol, start, start + 60_000))
    return {"m1_bars_in_one_day_at_age_days": bars, "ticks_in_one_minute_at_age_days": ticks}


def test_xm_account_and_pilot_instrument_facts(demo_broker: Mt5Broker, demo_account_ref: str) -> None:
    broker = demo_broker
    epoch = broker.session_epoch
    account = broker.account_info()
    terminal = broker.terminal_info()
    names = broker.symbol_names()
    classes = Counter(str(classify_asset(broker.symbol_info(n))) for n in names[:CLASSIFIED])
    now_s = broker.server_time()
    pilots: dict[str, Any] = {}
    for logical in PILOT:
        found = _resolve(names, logical)
        entry: dict[str, Any] = {"candidates": found}
        if found:
            name = found[0]
            try:
                broker.select_symbol(name)
                info = broker.symbol_info(name)
                tick = broker.last_tick(name)
                entry |= {
                    "name": name,
                    "info": _symbol(info),
                    "last_tick": {"time_msc": tick.time_msc, "bid": str(tick.bid), "ask": str(tick.ask)},
                    "margin_for_min_volume": str(
                        broker.calc_margin(BrokerOrderType.BUY, name, info.volume_min, tick.ask)
                    ),
                    "history": _depth(broker, name, now_s),
                }
            except BrokerSymbolError as exc:
                entry["error"] = type(exc).__name__
        pilots[logical] = entry
    proof = broker.attest(epoch)
    report = {
        "experiment": "xm-facts",
        "account_ref": demo_account_ref,  # jamais le numéro du compte
        "run_at_utc": datetime.now(UTC).isoformat(),
        "data_origin": str(proof.data_origin),
        "account": {
            "server": account.server,
            "trade_mode_raw": account.trade_mode_raw,
            "currency": account.currency,
            "leverage": account.leverage,
            "margin_mode_raw": account.margin_mode_raw,
            "margin_so_call_pct": str(account.margin_so_call_pct),
            "margin_so_so_pct": str(account.margin_so_so_pct),
            "limit_orders": account.limit_orders,
            "trade_allowed": account.trade_allowed,
            "trade_expert": account.trade_expert,
        },
        "terminal": {"build": terminal.build, "connected": terminal.connected, "algo_trading": terminal.trade_allowed},
        "catalogue": {"symbols": len(names), f"classes_of_first_{CLASSIFIED}": dict(classes)},
        "server_time_raw_s": now_s,
        "trading_sessions": "NOT_EXPOSED_BY_PYTHON_PACKAGE (H-SYM-01 : gardien MQL5)",
        "pilots": pilots,
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    (REPORTS / f"xm-facts-{demo_account_ref}-{stamp}.json").write_text(json.dumps(report, indent=2), "utf-8")
    assert account.trade_mode_raw == 0  # DÉMO
    assert all(p.get("candidates") for p in pilots.values()), "instrument pilote introuvable : voir le rapport"
