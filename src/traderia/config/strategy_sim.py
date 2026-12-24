"""Configuration du producteur de stratégie en simulation (ADR 0044, amendement 1), sans secret.

Ni le mode ni la provenance ne se règlent : le producteur est en ``DEMO`` et ``SIMULATED``, par construction. La base
visée est vérifiée au démarrage par ``storage/db/simulation.py`` ; cette configuration ne peut pas élargir la cible.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from traderia.storage.db.settings import DatabaseSettings

from .loading import load_yaml_model
from .simulation_market import SIMULATION_MARKET_FILE, SimulationMarket, load_simulation_market

DEFAULT_STRATEGY_SIM_PATH: Final = Path("config/ops/strategy-sim.yaml")


class _StrategyFile(BaseModel):
    """Ce que dit ``strategy-sim.yaml`` ; le marché vient de son propre fichier, jamais d'ici."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    database: DatabaseSettings
    strategy_id: Literal["trend-breakout", "mean-reversion"]
    strategy_version: Annotated[str, Field(pattern=r"^\d+\.\d+\.\d+$")]
    strategy_parameters: dict[str, JsonValue]
    poll_seconds: Annotated[int, Field(ge=1, le=60)]


class StrategySimConfig(_StrategyFile):
    """Ne donne aucun compte : celui des intentions vient de la session (``simulation_session``)."""

    market: SimulationMarket


def load_strategy_sim_config(path: Path = DEFAULT_STRATEGY_SIM_PATH) -> StrategySimConfig:
    """Lit aussi ``simulation-market.yaml``, dans le même dossier."""
    strategy = load_yaml_model(path, _StrategyFile)
    market = load_simulation_market(path.with_name(SIMULATION_MARKET_FILE))
    return StrategySimConfig(**{name: getattr(strategy, name) for name in _StrategyFile.model_fields}, market=market)


__all__ = ["DEFAULT_STRATEGY_SIM_PATH", "StrategySimConfig", "load_strategy_sim_config"]
