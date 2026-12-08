"""Relevé détaillé en DÉMO, LECTURE SEULE, des instruments pilotes chez XM (jalon 1.5). Second feu vert requis : il ne
se lance qu'après validation de la première lecture bornée (``test_mt5_readonly.py``) et un feu vert explicite de la
coordination citant le propriétaire.

    uv run pytest -m demo --demo-account xm-demo-a tests/demo/test_mt5_facts.py -p no:cacheprovider --no-cov

Ce que fait le relevé, sans aucun ordre ni vérification d'ordre (garde ``tests/unit/test_mt5_demo_guard.py``) :

1. instruments pilotes EURUSD, XAUUSD et US500, résolus d'après les noms réels du compte (``TRADERIA_PILOT_SYMBOLS``
   pour imposer les noms) ; caractéristiques MESURÉES : volumes minimal, maximal et pas, taille du contrat, taille et
   valeur du tick, devises, spread, niveaux de stop et de gel, modes d'exécution, de remplissage et d'expiration,
   swaps, disponibilité (mode de négociation du symbole, visibilité) ; dernier tick ;
2. marge d'une position au volume minimal par ``order_calc_margin`` (un CALCUL du terminal, pas un ordre) ;
3. abstention CALCULÉE, jamais contournée : si le volume minimal demande plus de marge que ``max_margin_fraction`` du
   capital de référence (min(solde, 100 USD)), ou si le plus petit stop admis par le serveur (niveau de stop plus
   spread) coûte plus que le risque par trade du mandat de mesure (``MEASUREMENT_RISK_PER_TRADE``), l'instrument est
   marqué ``ABSTAIN`` ; ni levier ni risque ne sont changés ;
4. historique MINIMAL : une journée de barres M1 et une minute de ticks à quelques âges croissants, ancrés sur le
   dernier tick observé ; jamais un téléchargement d'intervalle long.

Rapport JSON anonymisé dans ``var/experiments/`` : chaque valeur est ``measured`` (lue au terminal), ``computed``
(calculée ici ou par ``order_calc_margin``) ou ``assumed`` (hypothèse, avec sa référence). Les horaires de négociation
ne sont pas exposés par le paquet Python (H-SYM-01, gardien MQL5) : rapportés comme hypothèse, jamais devinés.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import pytest

from tests.demo.conftest import REPORTS
from traderia.core.contracts.control import MEASUREMENT_RISK_PER_TRADE, RiskLimits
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
REFERENCE_CAPITAL = Decimal(100)  # capital expérimental de référence (USD)
MAX_MARGIN_FRACTION = RiskLimits.model_fields["max_margin_fraction"].default
BAR_AGES_DAYS = (1, 7, 30)
TICK_AGES_DAYS = (1, 7)


def _pilots() -> tuple[str, ...]:
    chosen = tuple(s for s in os.environ.get("TRADERIA_PILOT_SYMBOLS", "").split(",") if s)
    return chosen[: len(PILOT)] or PILOT


def _resolve(names: tuple[str, ...], logical: str) -> list[str]:
    exact = [n for n in names if n == logical]
    return exact or sorted(n for n in names if n.upper().startswith(logical.upper()))[:5]


def _measured(info: BrokerSymbolInfo) -> dict[str, Any]:
    plain = {f: (str(v) if isinstance(v := getattr(info, f), Decimal) else v) for f in info.__dataclass_fields__}
    return plain | {
        "asset_class": str(classify_asset(info)),
        "execution_mode": str(EXECUTION_MODE_BY_RAW.get(info.execution_mode_raw)),
        "filling_modes": [str(m) for m in decode_flags(info.filling_flags_raw, FILLING_FLAGS)],
        "expiration_modes": [str(m) for m in decode_flags(info.expiration_flags_raw, EXPIRATION_FLAGS)],
        "calc_mode": str(CALC_MODE_BY_RAW.get(info.calc_mode_raw)),
        "swap_triple_day": str(WEEKDAY_BY_RAW.get(info.swap_rollover3days_raw)),
    }


def _abstention(info: BrokerSymbolInfo, margin: Decimal, capital: Decimal) -> dict[str, Any]:
    margin_cap = MAX_MARGIN_FRACTION * capital
    risk_cap = MEASUREMENT_RISK_PER_TRADE * capital
    value_per_tick = info.tick_value * info.volume_min  # monnaie du compte, au volume minimal
    min_stop_ticks = (Decimal(info.stops_level_points + info.spread_points) * info.point / info.tick_size).to_integral()
    min_stop_ticks = max(min_stop_ticks, Decimal(1))
    min_stop_cost = value_per_tick * min_stop_ticks
    reasons = []
    if margin > margin_cap:
        reasons.append("MARGIN_ABOVE_CAP")
    if min_stop_cost > risk_cap:
        reasons.append("SMALLEST_STOP_ABOVE_RISK")
    if info.volume_min <= 0 or info.tick_size <= 0:
        reasons.append("UNUSABLE_SPEC")
    return {
        "capital_reference": str(capital),
        "margin_cap": str(margin_cap),
        "risk_cap": str(risk_cap),
        "value_per_tick_at_min_volume": str(value_per_tick),
        "smallest_stop_ticks": str(min_stop_ticks),
        "smallest_stop_cost": str(min_stop_cost),
        "verdict": "ABSTAIN" if reasons else "WITHIN_LIMITS",
        "reasons": reasons,
    }


def _history(broker: Mt5Broker, symbol: str, anchor_s: int) -> dict[str, Any]:
    bars: dict[str, int] = {}
    ticks: dict[str, int] = {}
    for days in BAR_AGES_DAYS:
        start = anchor_s - days * 86_400
        bars[str(days)] = len(broker.bars_range(symbol, "M1", start, start + 86_400).open_time)
    for days in TICK_AGES_DAYS:
        start = (anchor_s - days * 86_400) * 1000
        ticks[str(days)] = len(broker.ticks_range(symbol, start, start + 60_000).time_msc)
    return {"anchor_raw_s": anchor_s, "m1_bars_in_one_day_at_age_days": bars, "ticks_in_one_minute_at_age_days": ticks}


def test_detailed_pilot_instrument_survey(demo_broker: Mt5Broker, demo_account_ref: str) -> None:
    broker = demo_broker
    epoch = broker.session_epoch
    account = broker.account_info()
    assert account.trade_mode_raw == 0  # DÉMO
    capital = min(account.balance, REFERENCE_CAPITAL)
    names = broker.symbol_names()
    pilots: dict[str, Any] = {}
    for logical in _pilots():
        found = _resolve(names, logical)
        entry: dict[str, Any] = {"candidates": found}
        if not found:
            pilots[logical] = entry
            continue
        name = found[0]
        try:
            info = broker.symbol_info(name)
            if not info.visible:
                entry["note"] = "symbole non visible : aucun prix lu (rien n'est modifié dans le terminal)"
                entry["measured"] = _measured(info)
                pilots[logical] = entry
                continue
            tick = broker.last_tick(name)
            margin = broker.calc_margin(BrokerOrderType.BUY, name, info.volume_min, tick.ask)
            entry |= {
                "name": name,
                "measured": _measured(info),
                "last_tick": {"time_msc_raw": tick.time_msc, "bid": str(tick.bid), "ask": str(tick.ask)},
                "computed": {
                    "margin_for_min_volume": str(margin),
                    "abstention": _abstention(info, margin, capital),
                },
                "history": _history(broker, name, tick.time_msc // 1000),
            }
        except BrokerSymbolError as exc:
            entry["error"] = type(exc).__name__
        pilots[logical] = entry
    proof = broker.attest(epoch)
    report = {
        "experiment": "xm-pilot-survey",
        "account_ref": demo_account_ref,  # alias, jamais le numéro
        "run_at_utc": datetime.now(UTC).isoformat(),
        "data_origin": str(proof.data_origin),
        "account": {"currency": account.currency, "leverage": account.leverage, "balance": str(account.balance)},
        "assumed": {
            "trading_sessions": "NON EXPOSÉES PAR LE PAQUET PYTHON (H-SYM-01, gardien MQL5)",
            "max_margin_fraction": f"{MAX_MARGIN_FRACTION} (RiskLimits, valeur par défaut du contrat)",
            "risk_per_trade": f"{MEASUREMENT_RISK_PER_TRADE} (mandat de mesure M1)",
            "last_tick_of_a_closed_market": "peut être ancien : aucun spread de marché ouvert n'en est déduit",
        },
        "pilots": pilots,
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    (REPORTS / f"xm-pilot-survey-{demo_account_ref}-{stamp}.json").write_text(json.dumps(report, indent=2), "utf-8")
    assert all(p.get("candidates") for p in pilots.values()), "instrument pilote introuvable : voir le rapport"
