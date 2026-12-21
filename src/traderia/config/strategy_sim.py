"""Configuration du producteur de stratégie en simulation (ADR 0044, amendement 1), sans secret.

Ni le mode ni la provenance ne se règlent : le producteur est en ``DEMO`` et ``SIMULATED``, par construction. La base
visée est vérifiée au démarrage par ``storage/db/simulation.py`` ; cette configuration ne peut pas élargir la cible.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from traderia.core.contracts.market import Timeframe
from traderia.storage.db.settings import DatabaseSettings

from .loading import load_yaml_model

DEFAULT_STRATEGY_SIM_PATH: Final = Path("config/ops/strategy-sim.yaml")


class SimulatedInstrument(BaseModel):
    """Instrument du jeu simulé ; ``point`` convertit en prix le spread des barres."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: Annotated[str, Field(pattern=r"^[A-Za-z0-9._#\-]+$", max_length=32)]
    point: Annotated[str, Field(pattern=r"^0\.\d{0,8}[1-9]$|^1$")]


class StrategySimConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    database: DatabaseSettings
    account_ref: Annotated[str, Field(pattern=r"^sim-[a-z0-9][a-z0-9\-]{1,40}$")]
    strategy_id: Literal["trend-breakout", "mean-reversion"]
    strategy_version: Annotated[str, Field(pattern=r"^\d+\.\d+\.\d+$")]
    strategy_parameters: dict[str, JsonValue]
    instruments: Annotated[tuple[SimulatedInstrument, ...], Field(min_length=1)]
    datasets: Annotated[dict[Timeframe, Path], Field(min_length=1)]
    """Dossier du jeu ``SIMULATED`` de chaque unité de temps."""
    poll_seconds: Annotated[int, Field(ge=1, le=60)]


def load_strategy_sim_config(path: Path = DEFAULT_STRATEGY_SIM_PATH) -> StrategySimConfig:
    return load_yaml_model(path, StrategySimConfig)


__all__ = ["DEFAULT_STRATEGY_SIM_PATH", "SimulatedInstrument", "StrategySimConfig", "load_strategy_sim_config"]
