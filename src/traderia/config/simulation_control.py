"""Configuration des faits de contrôle du service **simulé** (ADR 0044), sans secret.

- ``SimulationControl`` (versionné) : le compte simulé, la période de la vérification d'intégrité, la marge du
  calendrier et, par symbole, la commission et la mesure du spread de référence. La commission est la **seule** source
  du coût : le courtier factice et le contrôle la partagent, et un écart refuse le démarrage
  (``traderia.runtime.simulated_facts``).
- ``DeclaredCalendar`` (déclaré pour une session, daté à la main) : la période couverte et la liste des événements.
  Cette liste est obligatoire et **vide** : ``CalendarEvent`` est figé avec la source ``MQL5_CALENDAR``, et l'ADR 0046
  écarte toute fausse provenance. « Aucun événement simulé » est donc une déclaration, jamais une absence de lecture.

Aucun seuil du contrôle n'est ici : les âges maximaux restent ceux du Risk Engine.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Final, Literal, Self

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, JsonValue, field_validator, model_validator

from traderia.core.contracts.base import NonNegativeDecimal, Symbol, UtcDatetime

from .loading import load_yaml_model

DEFAULT_SIMULATION_CONTROL_PATH: Final = Path("config/ops/simulation-control.yaml")
LONGEST_DECLARED_PERIOD: Final = timedelta(days=7)
LARGEST_NEWS_WINDOW_MINUTES: Final = 240
"""Borne de ``HoldingRules.news_blackout_minutes`` : aucun mandat ne regarde plus loin."""


def _written(value: object) -> object:
    """Un montant s'écrit entre guillemets : un nombre à virgule de YAML n'est pas exact."""
    if not isinstance(value, str | Decimal):
        raise ValueError("montant attendu entre guillemets")
    return value


class SimulatedCost(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    symbol: Symbol
    commission_per_lot: Annotated[NonNegativeDecimal, BeforeValidator(_written)]
    """Par lot, prise à l'ouverture puis à la clôture. Un coût nul s'écrit ``"0"``."""
    spread_timeframe: Literal["M1", "M5", "M15", "H1"]
    spread_bars: Annotated[int, Field(ge=1, le=10_000)]
    """Dernières barres closes dont la médiane des spreads donne la référence."""
    spread_min_bars: Annotated[int, Field(ge=1)]
    """En dessous, la référence est inconnue."""

    @model_validator(mode="after")
    def _reachable(self) -> Self:
        if self.spread_min_bars > self.spread_bars:
            raise ValueError("spread_min_bars dépasse le nombre de barres lues")
        return self


class SimulationControl(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    account_ref: Annotated[str, Field(pattern=r"^sim-[a-z0-9][a-z0-9\-]{1,40}$")]
    integrity_check_period_seconds: Annotated[int, Field(ge=1, le=86_400)]
    calendar_coverage_margin_minutes: Annotated[int, Field(ge=LARGEST_NEWS_WINDOW_MINUTES, le=1_440)]
    costs: Annotated[tuple[SimulatedCost, ...], Field(min_length=1)]

    @field_validator("costs")
    @classmethod
    def _once(cls, value: tuple[SimulatedCost, ...]) -> tuple[SimulatedCost, ...]:
        if len({item.symbol for item in value}) != len(value):
            raise ValueError("symbole en double")
        return value


class DeclaredCalendar(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    declared_at: UtcDatetime
    """Date de la déclaration, écrite par celui qui la fait. Le contrôle en tire l'âge du calendrier."""
    covered_from: UtcDatetime
    covered_until: UtcDatetime
    events: Annotated[tuple[JsonValue, ...], Field(max_length=0)]

    @model_validator(mode="after")
    def _bounded(self) -> Self:
        if not timedelta(0) < self.covered_until - self.covered_from <= LONGEST_DECLARED_PERIOD:
            raise ValueError("période couverte : positive, sept jours au plus")
        return self


def load_simulation_control(path: Path = DEFAULT_SIMULATION_CONTROL_PATH) -> SimulationControl:
    return load_yaml_model(path, SimulationControl)


def load_declared_calendar(path: Path) -> DeclaredCalendar:
    """Aucun chemin par défaut : la déclaration est propre à une session."""
    return load_yaml_model(path, DeclaredCalendar)


__all__ = [
    "DEFAULT_SIMULATION_CONTROL_PATH",
    "LARGEST_NEWS_WINDOW_MINUTES",
    "LONGEST_DECLARED_PERIOD",
    "DeclaredCalendar",
    "SimulatedCost",
    "SimulationControl",
    "load_declared_calendar",
    "load_simulation_control",
]
