"""Ancienne et nouvelle règle des objectifs, sur les mêmes barres simulées. La grille vient de ``grid.json``, fixé avant
la première exécution. Données ``SIMULATED`` : une règle du moteur est mesurée, jamais une stratégie ni un marché."""

from __future__ import annotations

import concurrent.futures
import hashlib
import itertools
import json
import platform
import statistics
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import numpy as np
from scipy import stats

from traderia.lab.backtest import (
    REALISTIC,
    BacktestEngine,
    InstrumentParameters,
    SizingPolicy,
    TargetRule,
    build_series,
    summarize,
)
from traderia.lab.backtest import declared as assume
from traderia.lab.data.simulated import SimulationParameters, VolatilityRegime, generate_bars
from traderia.lab.library import library_factory
from traderia.strategies import MEAN_REVERSION, TREND_BREAKOUT

HERE = Path(__file__).resolve().parent
GRID = json.loads((HERE / "grid.json").read_text(encoding="utf-8"))
START = datetime(2026, 1, 5, tzinfo=UTC)
DEFINITIONS = {d.strategy_id: d for d in (TREND_BREAKOUT, MEAN_REVERSION)}
RULES: tuple[TargetRule, ...] = ("TOUCH", "ONE_TICK_THROUGH")
WORKERS = 5


def instrument(digits: int) -> InstrumentParameters:
    """Coûts identiques en prix dans les deux cas, sans glissement (il se compte en points entiers) : seul le pas de
    cotation change."""
    why = "hypothèse déclarée sur données simulées (aucune mesure XM)"
    point = Decimal(1).scaleb(-digits)
    scale = Decimal(10) ** (5 - digits)
    values: dict[str, Any] = {
        "point": point,
        "tick_size": point,
        "tick_value": scale,
        "contract_size": 100000,
        "volume_min": "0.01",
        "volume_max": 50,
        "volume_step": "0.01",
        "stops_level_points": 0,
        "margin_rate": "0.01",
        "spread_floor_points": 10 / scale,
        "commission_per_lot_per_side": "3.5",
        "slippage_points": 0,
        "swap_long_points": -5 / scale,
        "swap_short_points": -2 / scale,
        "rollover_utc_minute": 1320,
        "swap_triple_weekday": 3,
    }
    return InstrumentParameters.model_validate(
        {
            "parameters_id": f"simfx-{digits}-digits",
            "version": "1.0.0",
            "symbol": "SIMFX",
            "price_source": "sim-target-rule",
            "account_currency": "USD",
            "digits": digits,
            **{name: assume(str(value), why) for name, value in values.items()},
        }
    )


def trial(strategy: str, timeframe: str, digits: int, seed: int) -> dict[str, Any]:
    """Une série : les mêmes barres, chaque règle nommée explicitement au moteur."""
    definition = DEFINITIONS[strategy]
    spec = definition.specification(
        version="1.0.0", created_at=START, parameters={**definition.defaults, "timeframe": timeframe}
    )
    bars = generate_bars(
        SimulationParameters(
            symbol="SIMFX",
            timeframe=GRID["bar_timeframe"],
            start=START,
            bars=GRID["bars"],
            initial_price=Decimal(GRID["initial_price"]),
            digits=digits,
            spread_points=10 // 10 ** (5 - digits),
            regimes=(
                VolatilityRegime(label="only", annual_volatility=GRID["annual_volatility"], mean_duration_bars=50),
            ),
        ),
        seed=seed,
    )
    out: dict[str, Any] = {"strategy": strategy, "timeframe": timeframe, "digits": digits, "seed": seed}
    for rule in RULES:
        runner = library_factory(spec)(seed)
        engine = BacktestEngine(
            build_series(bars, runner.timeframes),
            {"SIMFX": instrument(digits)},
            execution_timeframe=GRID["bar_timeframe"],
            target_rule=rule,
        )
        found = summarize(engine.run(runner, scenario=REALISTIC, sizing=SizingPolicy(initial_capital=Decimal(1000))))
        reasons = found["exit_reasons"]
        assert isinstance(reasons, dict)  # noqa: S101 (forme de summarize)
        out[rule] = {
            "n_trades": found["n_trades"],
            "mean_r": found["mean_r"],
            "total_r": found["total_r"],
            "targets": reasons.get("TARGET", 0),
            "stops": reasons.get("STOP", 0),
            "trades_sha256": found["trades_sha256"],
        }
    return out


def difference(trials: list[dict[str, Any]], name: str) -> dict[str, Any]:
    values = [t["ONE_TICK_THROUGH"][name] - t["TOUCH"][name] for t in trials]
    mean, n = statistics.fmean(values), len(values)
    half = stats.t.ppf(0.975, n - 1) * statistics.stdev(values) / n**0.5
    return {
        "mean": round(mean, 5),
        "t_95": [round(mean - half, 5), round(mean + half, 5)],
        "lower": sum(v < 0 for v in values),
    }


def summary(key: tuple[str, str, int], trials: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"strategy": key[0], "timeframe": key[1], "digits": key[2], "series": len(trials)}
    out["identical_series"] = sum(t["TOUCH"]["trades_sha256"] == t["ONE_TICK_THROUGH"]["trades_sha256"] for t in trials)
    for rule in RULES:
        total = {name: sum(t[rule][name] for t in trials) for name in ("n_trades", "targets", "stops")}
        total["mean_r"] = round(sum(t[rule]["total_r"] for t in trials) / total["n_trades"], 5)
        out[rule] = total
    return {**out, "mean_r": difference(trials, "mean_r"), "total_r": difference(trials, "total_r")}


def main() -> None:
    first = GRID["seeds"]["first"]
    cells = list(itertools.product(GRID["strategies"], GRID["decision_timeframes"], GRID["digits"]))
    jobs = [(*cell, seed) for cell in cells for seed in range(first, first + GRID["seeds"]["count"])]
    with concurrent.futures.ProcessPoolExecutor(WORKERS) as pool:
        trials = list(pool.map(trial, *zip(*jobs, strict=True)))
    results = {
        "data_origin": GRID["data_origin"],
        "grid_sha256": hashlib.sha256((HERE / "grid.json").read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        "python": platform.python_version(),
        "numpy": np.__version__,
        "cells": [summary(c, [t for t in trials if (t["strategy"], t["timeframe"], t["digits"]) == c]) for c in cells],
        "trials": trials,
    }
    (HERE / "results.json").write_text(
        json.dumps(results, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n"
    )
    for cell in results["cells"]:
        print(json.dumps(cell, ensure_ascii=False))


if __name__ == "__main__":
    main()
