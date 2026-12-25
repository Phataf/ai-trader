"""Expérience en DÉMO, LECTURE SEULE : convention des horodatages de XM (hypothèses H-CLK-01, H-MT5-05). Préparée,
jamais lancée sans l'accord du propriétaire ; à rejouer de part et d'autre de chaque changement d'heure.

    uv run pytest -m demo --demo-account xm-demo-a tests/demo/test_mt5_timestamps.py -p no:cacheprovider --no-cov

Ce que fait l'expérience, marché OUVERT (en semaine, hors fermeture quotidienne) :

1. relève le dernier tick de quelques symboles actifs (une fois par seconde et par symbole, limites livrées) et ne
   retient que les ticks VIVANTS, apparus entre deux relevés (``LiveTickProbe``) : rien n'est déduit d'une cotation
   ancienne ;
2. confronte chaque mesure à la convention documentée (UTC, aucune conversion) ;
3. vérifie que ``copy_ticks_range`` rend le même tick à la même valeur brute et que ``copy_rates_range`` place la barre
   M1 à la minute de ce tick (même échelle de temps pour les trois fonctions, bornes en entiers) ;
4. écrit un rapport JSON dans ``var/experiments/`` (hors dépôt) : référence du compte (jamais son numéro), heures de
   réception, valeurs brutes, bornes de l'écart, verdict.

Marché fermé : aucune mesure vivante, le test est ignoré (jamais un décalage déduit). Mesure contradictoire : le test
échoue et l'écart est exposé ; la convention ne change que par décision du propriétaire (``docs/runbook/xm-facts.md``).
Aucun ``order_check`` ni ``order_send`` (garde ``tests/unit/test_mt5_demo_guard.py``).
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any

import pytest

from tests.demo.conftest import REPORTS
from traderia.core.contracts.enums import AssetClass
from traderia.mt5.adapter import Mt5Broker
from traderia.mt5.discovery import classify_asset
from traderia.mt5.timestamps import (
    LiveTickProbe,
    OffsetMeasurement,
    ProbeStatus,
    TimestampConvention,
    TimestampNormalizer,
    measure_offset,
)

pytestmark = [pytest.mark.demo, pytest.mark.windows]

POLLS_PER_SYMBOL = 40  # une seconde chacun au plus (limite par symbole)
MAX_SYMBOLS = 3
MEASUREMENTS_PER_SYMBOL = 5


def _symbols(broker: Mt5Broker) -> list[str]:
    chosen = [s for s in os.environ.get("TRADERIA_PROBE_SYMBOLS", "").split(",") if s]
    if chosen:
        return chosen[:MAX_SYMBOLS]
    majors = []
    for name in broker.symbol_names():
        info = broker.symbol_info(name)
        if info.visible and classify_asset(info) is AssetClass.FX_MAJOR:
            majors.append(name)
        if len(majors) == MAX_SYMBOLS:
            break
    return majors


def _cross_check(broker: Mt5Broker, symbol: str, raw_msc: int) -> dict[str, Any]:
    ticks = broker.ticks_range(symbol, raw_msc - 2000, raw_msc + 1)
    minute = raw_msc // 60_000 * 60
    bars = broker.bars_range(symbol, "M1", minute, minute + 60)
    return {
        "tick_found_in_copy_ticks_range": raw_msc in ticks.time_msc,
        "m1_bar_open_time_matches": bars.open_time == (minute,),
    }


def _row(symbol: str, measurement: OffsetMeasurement, status: ProbeStatus, offset: int | None) -> dict[str, Any]:
    evidence = measurement.evidence
    return {
        "symbol": symbol,
        "raw_msc": evidence.raw_msc,
        "not_before_utc": evidence.not_before_utc.isoformat(),
        "seen_at_utc": evidence.seen_at_utc.isoformat(),
        "offset_low_seconds": round(measurement.low_seconds, 3),
        "offset_high_seconds": round(measurement.high_seconds, 3),
        "status": str(status),
        "measured_offset_seconds": offset,
    }


def test_timestamp_convention_on_live_ticks(demo_broker: Mt5Broker, demo_account_ref: str) -> None:
    broker = demo_broker
    epoch = broker.session_epoch
    normalizer = TimestampNormalizer(demo_account_ref, TimestampConvention.UTC)
    rows: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    for symbol in _symbols(broker):
        broker.select_symbol(symbol)
        probe = LiveTickProbe()
        found = 0
        for _ in range(POLLS_PER_SYMBOL):
            tick = broker.last_tick(symbol)
            evidence = probe.poll(tick.time_msc, datetime.now(UTC))
            measurement = measure_offset(evidence) if evidence is not None else None
            if measurement is None:
                continue
            result = normalizer.assess(measurement)
            rows.append(_row(symbol, measurement, result.status, result.measured_offset_seconds))
            if found == 0:
                checks.append({"symbol": symbol, **_cross_check(broker, symbol, measurement.evidence.raw_msc)})
            found += 1
            if found == MEASUREMENTS_PER_SYMBOL:
                break
    proof = broker.attest(epoch)
    statuses = {r["status"] for r in rows}
    verdict = (
        "CONTRADICTED"
        if str(ProbeStatus.CONTRADICTED) in statuses
        else "CONSISTENT"
        if str(ProbeStatus.CONSISTENT) in statuses
        else "INCONCLUSIVE"
    )
    report = {
        "experiment": "mt5-timestamp-convention",
        "account_ref": demo_account_ref,
        "run_at_utc": datetime.now(UTC).isoformat(),
        "convention_tested": str(normalizer.convention),
        "provenance": {**asdict(proof), "data_origin": str(proof.data_origin)},
        "measurements": rows,
        "cross_checks": checks,
        "verdict": verdict,
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    (REPORTS / f"timestamps-{demo_account_ref}-{stamp}.json").write_text(json.dumps(report, indent=2), "utf-8")

    if not rows:
        pytest.skip("marché fermé ou symboles inactifs : aucune mesure vivante, rien n'est déduit")
    assert verdict != "CONTRADICTED", f"convention UTC contredite : voir le rapport ({normalizer.contradiction})"
    assert all(c["tick_found_in_copy_ticks_range"] for c in checks), "copy_ticks_range : échelle différente"
    assert all(c["m1_bar_open_time_matches"] for c in checks), "copy_rates_range : échelle différente"
