"""Session simulée : le compte sous lequel le producteur publie et que juge le service de contrôle.

Un fichier par session, ``config/ops/sessions/sim-sNN.yaml``, lu par les deux processus. Son chemin est toujours donné :
aucune valeur par défaut, donc aucune session ouverte par oubli. ``sim-s00`` n'existe pas. Le compte qui a généré les
barres (``simulation-market.yaml``) ne porte jamais une session. Aucun secret, aucun compte XM.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Final

from pydantic import BaseModel, ConfigDict, Field

from .loading import ConfigError, load_yaml_model

SIMULATION_SESSION_PATTERN: Final = r"^sim-s(0[1-9]|[1-9][0-9])$"


class SimulationSession(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    account_ref: Annotated[str, Field(pattern=SIMULATION_SESSION_PATTERN)]


def load_simulation_session(path: Path) -> SimulationSession:
    """Refuse aussi un fichier qui porte le nom d'une autre session : le chemin tapé dit donc le compte ouvert."""
    session = load_yaml_model(path, SimulationSession)
    if path.name != f"{session.account_ref}.yaml":
        raise ConfigError(f"{path} : nom du fichier différent de la session {session.account_ref}")
    return session


__all__ = ["SIMULATION_SESSION_PATTERN", "SimulationSession", "load_simulation_session"]
