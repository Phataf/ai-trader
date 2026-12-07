"""Type d'environnement de la base (migration 0003, ADR 0034 § 3) et refus de démarrer d'un service incompatible.

Un service compare au démarrage la provenance de son port au type de sa base : port ``SIMULATED`` avec une base
``OPERATIONAL``, ou port XM avec une base ``SIMULATION``, est un refus de démarrer. Une base sans type (antérieure à la
0003) est aussi un refus : rien ne prouve alors le cloisonnement.
"""

from __future__ import annotations

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import ProgrammingError

from traderia.core.contracts.enums import DataOrigin
from traderia.core.provenance import EnvironmentKind, environment_refusal


class EnvironmentStartupRefusedError(RuntimeError):
    """Le port d'un service ne correspond pas au type de sa base, ou la base n'a pas de type."""


def read_environment_kind(connection: Connection) -> EnvironmentKind | None:
    """Type inscrit par la migration 0003 ; ``None`` si la base n'en a pas (révision antérieure)."""
    try:
        with connection.begin_nested():
            value = connection.execute(text("SELECT kind FROM tia.environment")).scalar_one_or_none()
    except ProgrammingError:  # table absente : base antérieure à la 0003
        return None
    return None if value is None else EnvironmentKind(value)


def check_startup(engine: Engine, port_origin: DataOrigin) -> EnvironmentKind:
    """Rend le type de la base si le port lui correspond ; ``EnvironmentStartupRefusedError`` sinon."""
    with engine.connect() as connection:
        kind = read_environment_kind(connection)
    if kind is None:
        raise EnvironmentStartupRefusedError(
            "base sans type d'environnement (migration 0003 absente) : démarrage refusé"
        )
    refusal = environment_refusal(port_origin, kind)
    if refusal is not None:
        raise EnvironmentStartupRefusedError(f"démarrage refusé : {refusal}")
    return kind


__all__ = ["EnvironmentStartupRefusedError", "check_startup", "read_environment_kind"]
