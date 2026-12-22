"""Réglages de la boucle du service **simulé** (ADR 0044), sans secret : chaque nombre est ici, borné et sans défaut.

La période de la vérification d'intégrité reste dans ``simulation-control.yaml``. Aucun seuil du contrôle n'est ici.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Final, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .loading import load_yaml_model

DEFAULT_SIMULATION_LOOP_PATH: Final = Path("config/ops/simulation-loop.yaml")


class SimulationLoop(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    pass_delay_seconds: Annotated[int, Field(ge=1, le=10)]
    """Attente entre deux passages ; sous l'âge d'un battement dégradé."""
    quote_max_age_seconds: Annotated[int, Field(ge=2, le=60)]
    """Au-delà, un prix que la source dit à jour compte comme un échec."""
    rebuild_retry_seconds: Annotated[int, Field(ge=1, le=60)]
    """Entre deux essais, tant que la passerelle est fermée : aucune sortie ne part pendant ce temps."""
    set_aside_retry_seconds: Annotated[int, Field(ge=5, le=3600)]
    """Entre deux essais, quand seules les entrées sont retenues."""
    sweep_period_seconds: Annotated[int, Field(ge=1, le=60)]
    max_intents_per_pass: Annotated[int, Field(ge=1, le=20)]

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.set_aside_retry_seconds < self.rebuild_retry_seconds:
            raise ValueError("set_aside_retry_seconds sous rebuild_retry_seconds")
        return self


def load_simulation_loop(path: Path = DEFAULT_SIMULATION_LOOP_PATH) -> SimulationLoop:
    return load_yaml_model(path, SimulationLoop)


__all__ = ["DEFAULT_SIMULATION_LOOP_PATH", "SimulationLoop", "load_simulation_loop"]
