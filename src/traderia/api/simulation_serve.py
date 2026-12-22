"""Règles de lancement de l'API de lecture de SIMULATION (``traderia api serve-sim``), sur DEV-SIM seulement.

- **Port** : ``8766``, figé. L'API du propriétaire garde ``8765`` (``traderia.api.serve``) et ne change pas.
- **Adresse** : boucle locale seulement, comme l'API du propriétaire.
- **Base** : DEV-SIM et aucune autre. La garde commune des processus de simulation
  (``traderia.storage.db.simulation``) exige l'hôte, le port, le nom, ``sslmode``, le rôle de session, le type
  ``SIMULATION`` et la révision du schéma égale à la tête du code. Aucun mot de passe, aucun coffre.
- **Droits** : ceux de ``tia_ui`` exactement (``traderia.api.startup_rights``), les vues de la simulation comprises
  (migration 0019), plus la seule lecture de ``public.alembic_version``, posée sur DEV-SIM par son administrateur pour
  que la garde lise la révision.

Le moindre écart, ou une lecture impossible, refuse le démarrage, ferme le moteur et nomme ce qui diffère.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict
from sqlalchemy import Connection, Engine

from traderia.api.serve import API_ROLE, SIMULATION_API_PORT, ApiServeRefusedError, ServePlan, is_loopback
from traderia.api.startup_rights import rights_refusal, simulation_rights_deviations
from traderia.config.loading import load_yaml_model
from traderia.core.contracts.enums import DataOrigin
from traderia.storage.db.settings import DatabaseSettings
from traderia.storage.db.simulation import SimulationDatabaseRefusedError, open_simulation_engine

DEFAULT_SIMULATION_API_PATH: Final = Path("config/ops/api-sim.yaml")
ALEMBIC_READS: Final = frozenset(
    {"lecture en trop public.alembic_version.version_num", "table public.alembic_version:SELECT"}
)


class _SimulationApiConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    database: DatabaseSettings


def load_simulation_api_settings(path: Path = DEFAULT_SIMULATION_API_PATH) -> DatabaseSettings:
    """Cible déclarée dans le fichier ; la garde la compare à la cible figée dans le code."""
    return load_yaml_model(path, _SimulationApiConfig).database


def plan_simulation_serve(*, host: str) -> ServePlan:
    """Lancement sur 8766, provenance ``SIMULATED`` ; ``ApiServeRefusedError`` hors de la boucle locale."""
    if not is_loopback(host):
        raise ApiServeRefusedError(
            f"adresse {host!r} refusée : boucle locale seulement (127.0.0.1 ou ::1), l'API n'a pas "
            "d'authentification avant le jalon 4.7"
        )
    return ServePlan(host=host, port=SIMULATION_API_PORT, origin=DataOrigin.SIMULATED)


def open_simulation_api_engine(
    settings: DatabaseSettings,
    *,
    open_engine: Callable[[DatabaseSettings, str], Engine] = open_simulation_engine,
    deviations: Callable[[Connection, str], Sequence[str]] = simulation_rights_deviations,
) -> Engine:
    """Moteur de DEV-SIM sous ``tia_ui``, base puis droits vérifiés avant d'être rendu."""
    engine = open_engine(settings, API_ROLE)
    try:
        with engine.connect() as connection:
            found = [item for item in deviations(connection, API_ROLE) if item not in ALEMBIC_READS]
    except Exception as error:
        engine.dispose()
        raise SimulationDatabaseRefusedError((f"lecture impossible ({type(error).__name__})",)) from error
    if found:
        engine.dispose()
        raise SimulationDatabaseRefusedError((rights_refusal(found, API_ROLE),))
    return engine


__all__ = [
    "ALEMBIC_READS",
    "DEFAULT_SIMULATION_API_PATH",
    "SIMULATION_API_PORT",
    "load_simulation_api_settings",
    "open_simulation_api_engine",
    "plan_simulation_serve",
]
