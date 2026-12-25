"""Réglages du service de contrôle **simulé** (ADR 0044), sans secret : l'arrêt, l'âge des lectures, la stratégie
déclarée et le courtier factice. Chaque valeur est écrite, bornée et sans défaut, sauf le mode d'exécution d'un symbole,
au marché s'il n'est pas écrit.

- Le point de cotation n'est pas ici : il vient du marché simulé (``simulation-market.yaml``), et ``digits`` doit lui
  correspondre. La commission vient de ``simulation-control.yaml``. Une valeur n'a donc qu'une source.
- Les âges sont ceux que ``control`` et ``mt5`` exigent ; ce module ne les applique pas.
- Rien n'est mesuré chez XM : les caractéristiques du symbole sont fictives.
"""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Final, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator, model_validator

from traderia.core.contracts.base import PositiveDecimal, Symbol
from traderia.core.contracts.enums import ExecutionMode, StrategyHorizon

from .loading import ConfigError, load_yaml_model
from .simulation_session import SIMULATION_SESSION_PATTERN, SimulationSession, load_simulation_session

DEFAULT_SIMULATION_SERVICE_PATH: Final = Path("config/ops/simulation-service.yaml")
SIMULATED_EXECUTION_MODES: Final = frozenset({ExecutionMode.MARKET, ExecutionMode.INSTANT})
SIMULATION_SESSIONS: Final = Path("config/ops/sessions")
"""Dossier des sessions déclarées, le seul que le service et l'arrêt d'urgence de la simulation connaissent."""


def _written(value: object) -> object:
    """Une quantité s'écrit entre guillemets : un nombre à virgule de YAML n'est pas exact."""
    if not isinstance(value, str | Decimal):
        raise ValueError("quantité attendue entre guillemets")
    return value


Exact = Annotated[PositiveDecimal, BeforeValidator(_written)]
Seconds = Annotated[int, Field(ge=1)]


class ReadingAges(BaseModel):
    """Âge maximal de chaque lecture, au jugement d'une entrée. Bornes : ``RiskAssemblyLimits``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    account_max_age_seconds: Seconds
    spec_max_age_seconds: Seconds
    clock_skew_seconds: Annotated[int, Field(ge=0)]
    ledger_max_age_seconds: Seconds
    margin_max_age_seconds: Seconds
    server_clock_max_age_seconds: Seconds
    measures_max_age_seconds: Seconds


class SendingAges(BaseModel):
    """Âge maximal de chaque lecture, juste avant l'envoi. Bornes : ``PreparationLimits``."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    read_max_age_seconds: Seconds
    quote_max_age_seconds: Seconds
    spec_max_age_seconds: Seconds
    clock_skew_seconds: Annotated[int, Field(ge=0)]


class StrategyDeclaration(BaseModel):
    """Stratégie exacte que la session peut suivre, sans aucune admission. Une version ou une empreinte différente
    refuse chaque entrée. Un test compare cette déclaration à la stratégie du producteur."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    strategy_id: Annotated[str, Field(min_length=1, max_length=64)]
    version: Annotated[str, Field(pattern=r"^\d+\.\d+\.\d+$")]
    artifact_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    config_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    horizon: StrategyHorizon


class FictitiousSymbol(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: Symbol
    currency_base: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    currency_profit: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    digits: Annotated[int, Field(ge=0, le=10)]
    contract_size: Exact
    tick_value: Exact
    """Valeur d'un point pour un lot, dans la devise du compte."""
    volume_min: Exact
    volume_max: Exact
    volume_step: Exact
    stops_level_points: Annotated[int, Field(ge=0, le=1000)]
    freeze_level_points: Annotated[int, Field(ge=0, le=1000)]
    margin_per_lot: Exact
    execution_mode: ExecutionMode = ExecutionMode.MARKET
    """Mode du courtier factice, jamais une mesure XM ; il ne change aucune règle de contrôle. En ``INSTANT``, la
    simulation n'exerce pas l'exécution « au marché », où rien ne plafonne le prix."""

    @field_validator("execution_mode")
    @classmethod
    def _simulated(cls, value: ExecutionMode) -> ExecutionMode:
        if value not in SIMULATED_EXECUTION_MODES:
            raise ValueError("mode d'exécution non simulé")
        return value

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if not self.volume_step <= self.volume_min <= self.volume_max:
            raise ValueError("volumes : pas, minimum et maximum dans l'ordre")
        return self


class FictitiousBroker(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")]
    leverage: Annotated[int, Field(ge=1, le=1000)]
    magic: Annotated[int, Field(ge=1, le=2_147_483_647)]
    """Numéro du programme, porté par chaque ordre ; ``0`` serait celui des ordres passés à la main."""
    symbols: Annotated[tuple[FictitiousSymbol, ...], Field(min_length=1)]

    @field_validator("symbols")
    @classmethod
    def _once(cls, value: tuple[FictitiousSymbol, ...]) -> tuple[FictitiousSymbol, ...]:
        if len({item.symbol for item in value}) != len(value):
            raise ValueError("symbole en double")
        return value


class SimulationService(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    stop_wait_seconds: Annotated[int, Field(ge=30, le=3600)]
    """Attente après la demande d'arrêt, le temps que chaque position se ferme."""
    register_rewrite_seconds: Annotated[int, Field(ge=1, le=60)]
    reading: ReadingAges
    sending: SendingAges
    strategy: StrategyDeclaration
    broker: FictitiousBroker


def load_simulation_service(path: Path = DEFAULT_SIMULATION_SERVICE_PATH) -> SimulationService:
    return load_yaml_model(path, SimulationService)


def declared_sessions(directory: Path = SIMULATION_SESSIONS) -> tuple[str, ...]:
    """Sessions déclarées, d'après le nom de leur fichier. Le contenu n'est pas lu ici : un fichier abîmé n'empêche donc
    pas d'arrêter, et un fichier d'un autre nom n'ouvre aucune session. ``ConfigError`` si aucune n'est déclarée."""
    names = sorted(path.stem for path in directory.glob("*.yaml"))
    sessions = tuple(name for name in names if re.fullmatch(SIMULATION_SESSION_PATTERN, name))
    if not sessions:
        raise ConfigError(f"{directory.as_posix()} : aucune session déclarée")
    return sessions


def load_declared_session(path: Path, directory: Path = SIMULATION_SESSIONS) -> SimulationSession:
    """Refuse aussi un fichier rangé ailleurs : l'arrêt d'urgence de la simulation ne nommerait pas cette session."""
    session = load_simulation_session(path)
    if path.resolve().parent != directory.resolve():
        raise ConfigError(f"{path} : fichier de session hors de {directory.as_posix()}")
    return session


__all__ = [
    "DEFAULT_SIMULATION_SERVICE_PATH",
    "SIMULATION_SESSIONS",
    "FictitiousBroker",
    "FictitiousSymbol",
    "ReadingAges",
    "SendingAges",
    "SimulationService",
    "StrategyDeclaration",
    "declared_sessions",
    "load_declared_session",
    "load_simulation_service",
]
