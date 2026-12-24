"""Démarrage du producteur de stratégie sur de vrais fichiers : un petit marché simulé, M15 générée puis D1 agrégée.

Même configuration que celle livrée, sauf la racine du catalogue et les jeux. Données fictives."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, Final

import yaml

from traderia.config.simulation_market import SIMULATION_MARKET_FILE
from traderia.config.simulation_session import SimulationSession
from traderia.config.strategy_sim import StrategySimConfig, load_strategy_sim_config
from traderia.core.contracts import TradeIntent
from traderia.core.contracts.lab import DatasetDescriptor
from traderia.core.ports import FixedClock
from traderia.lab.backtest.daily_export import export_daily
from traderia.lab.data import DatasetCatalog, generate_simulated
from traderia.lab.data.server_days import NEW_YORK_17
from traderia.lab.data.simulated import SimulationParameters, VolatilityRegime
from traderia.strategies.producer import IntentProducer

OPS: Final = Path(__file__).resolve().parents[1] / "config" / "ops"
SESSION: Final = SimulationSession(account_ref="sim-s01")
SHIFT: Final = timedelta(weeks=156)
OPENING: Final = datetime(2023, 12, 3, 22, tzinfo=UTC)
START: Final = datetime(2023, 12, 18, 8, tzinfo=UTC) + SHIFT
"""Un lundi de décembre 2026 : dix journées closes derrière lui."""
QUARTER: Final = timedelta(minutes=15)


class SteppingClock:
    """Horloge du test : elle n'avance que sur demande."""

    def __init__(self, now: datetime = START) -> None:
        self._now = now

    def now(self) -> datetime:
        return self._now

    def advance(self, step: timedelta = QUARTER) -> None:
        self._now += step


def small_configuration(folder: Path, *, daily: bool = True) -> StrategySimConfig:
    """Écrit les deux jeux et les deux fichiers de configuration dans ``folder``, puis relit la configuration."""
    catalog, clock = DatasetCatalog(folder / "sim"), FixedClock(START)
    parameters = SimulationParameters(
        symbol="EURUSD",
        timeframe="M15",
        start=OPENING,
        bars=3 * 480,
        initial_price=Decimal("1.05000"),
        digits=5,
        spread_points=9,
        regimes=(VolatilityRegime(label="calm", annual_volatility=0.08, mean_duration_bars=500),),
        session="new_york_17",
    )
    source, _ = generate_simulated(
        catalog, parameters, seed=3, dataset_id="sim-small-m15", version="1.0.0", title="M15 fictif", clock=clock
    )
    datasets = {"M15": _named(source)}
    if daily:
        days, _ = export_daily(
            catalog, source, day_id=NEW_YORK_17, dataset_id="sim-small-d1", version="1.0.0", clock=clock
        )
        datasets["D1"] = _named(days)
    market: dict[str, Any] = yaml.safe_load((OPS / SIMULATION_MARKET_FILE).read_text(encoding="utf-8"))
    market |= {"root": str(folder / "sim"), "datasets": datasets}
    (folder / SIMULATION_MARKET_FILE).write_text(yaml.safe_dump(market), encoding="utf-8", newline="\n")
    strategy = folder / "strategy-sim.yaml"
    strategy.write_bytes((OPS / "strategy-sim.yaml").read_bytes())
    return load_strategy_sim_config(strategy)


def _named(item: DatasetDescriptor) -> dict[str, str]:
    return {"dataset_id": item.dataset_id, "version": item.version, "content_sha256": item.content_sha256}


def run_until(
    producer: IntentProducer, clock: SteppingClock, stop: Callable[[list[TradeIntent]], bool], *, quarters: int = 440
) -> list[TradeIntent]:
    """Une passe par quart d'heure, jusqu'à ``stop`` ou jusqu'à la fin de la semaine."""
    done: list[TradeIntent] = []
    for _ in range(quarters):
        done += producer.step()
        if stop(done):
            break
        clock.advance()
    return done
