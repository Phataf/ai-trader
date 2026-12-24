"""Marché simulé commun au producteur de stratégie et au courtier factice, sans secret.

Un seul fichier nomme le jeu de chaque unité de temps, son empreinte, le décalage, les instruments et le compte. Deux
processus qui le lisent voient donc le même marché ; une empreinte différente refuse le démarrage. Ce module ne donne
que des valeurs : il n'ouvre ni jeu, ni cotation.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Annotated, Final

from pydantic import BaseModel, ConfigDict, Field, field_validator

from traderia.core.contracts.market import Timeframe

from .loading import load_yaml_model
from .symbols import InstrumentName

SIMULATION_MARKET_FILE: Final = "simulation-market.yaml"
DEFAULT_SIMULATION_MARKET_PATH: Final = Path("config/ops") / SIMULATION_MARKET_FILE


class SimulatedInstrument(BaseModel):
    """Instrument du jeu simulé. ``point`` convertit en prix le spread des barres ; ``instrument`` est le nom canonique
    que les règles comparent. Il est obligatoire : un compte simulé n'a aucune exemption."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: Annotated[str, Field(pattern=r"^[A-Za-z0-9._#\-]+$", max_length=32)]
    point: Annotated[str, Field(pattern=r"^0\.\d{0,8}[1-9]$|^1$")]
    instrument: InstrumentName


class SimulatedDataset(BaseModel):
    """Version exacte d'un jeu du catalogue local, liée par l'empreinte de son contenu."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    dataset_id: Annotated[str, Field(pattern=r"^sim-[a-z0-9][a-z0-9_\-]{1,59}$")]
    version: Annotated[str, Field(pattern=r"^\d+\.\d+\.\d+$")]
    content_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class SimulationMarket(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    account_ref: Annotated[str, Field(pattern=r"^sim-[a-z0-9][a-z0-9\-]{1,40}$")]
    """Compte qui a généré les barres ; jamais celui d'une session (``simulation_session``)."""
    shift_weeks: Annotated[int, Field(ge=1, le=520)]
    """Semaines ajoutées aux dates du jeu ; l'horloge reste réelle."""
    instruments: Annotated[tuple[SimulatedInstrument, ...], Field(min_length=1)]
    root: Path
    """Racine du catalogue local, jamais versionné."""
    datasets: Annotated[dict[Timeframe, SimulatedDataset], Field(min_length=1)]

    @field_validator("instruments")
    @classmethod
    def _once(cls, value: tuple[SimulatedInstrument, ...]) -> tuple[SimulatedInstrument, ...]:
        if len({item.symbol for item in value}) != len(value):
            raise ValueError("symbole en double")
        if len({item.instrument for item in value}) != len(value):
            raise ValueError("instrument en double")
        return value

    @property
    def points(self) -> dict[str, Decimal]:
        return {item.symbol: Decimal(item.point) for item in self.instruments}

    @property
    def by_symbol(self) -> dict[str, str]:
        """Symbole vers instrument canonique, pour tout compte de session."""
        return {item.symbol: item.instrument for item in self.instruments}

    @property
    def directories(self) -> dict[Timeframe, Path]:
        return {unit: self.root / item.dataset_id / item.version for unit, item in self.datasets.items()}

    @property
    def content(self) -> dict[Timeframe, str]:
        return {unit: item.content_sha256 for unit, item in self.datasets.items()}


def load_simulation_market(path: Path = DEFAULT_SIMULATION_MARKET_PATH) -> SimulationMarket:
    return load_yaml_model(path, SimulationMarket)


__all__ = [
    "DEFAULT_SIMULATION_MARKET_PATH",
    "SIMULATION_MARKET_FILE",
    "SimulatedDataset",
    "SimulatedInstrument",
    "SimulationMarket",
    "load_simulation_market",
]
