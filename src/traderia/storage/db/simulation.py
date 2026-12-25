"""Garde de démarrage des processus de simulation : la seule base admise est celle de DEV-SIM (ADR 0044, amendement 1).

DEV-SIM est une base jetable, en authentification locale sans mot de passe. Sans garde, une erreur de configuration
suffirait à viser une autre base du même hôte, dont celle du propriétaire. Avant toute connexion : hôte, port, nom et
``sslmode``. Ensuite, dans la base : son nom, le rôle, le type ``SIMULATION`` et la révision du schéma, égale à la tête
du code. Le moindre écart, ou une lecture impossible, refuse le démarrage et ferme le moteur. Le refus nomme ce qui
diffère, jamais la valeur lue.

La révision se lit dans ``public.alembic_version``, qu'aucune migration n'accorde aux rôles de service : le droit est
posé sur DEV-SIM par son administrateur. Partout ailleurs, la lecture échoue, donc le démarrage est refusé.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Final

from sqlalchemy import Engine, text

from traderia.core.provenance import EnvironmentKind

from .environment import read_environment_kind
from .migrate import head_revision
from .settings import DatabaseSettings, make_engine


@dataclass(frozen=True, slots=True)
class SimulationTarget:
    host: str
    port: int
    database: str


DEV_SIM: Final = SimulationTarget(host="127.0.0.1", port=5436, database="traderia_sim")
SIMULATION_ROLES: Final = frozenset({"tia_strategy", "tia_control", "tia_exec", "tia_ui"})
"""Rôles dont la connexion est ouverte sur DEV-SIM."""

SERVICE_LIMITS: Final = "-c lock_timeout=5s -c statement_timeout=10s"
"""Attentes du service simulé, bien plus courtes que la péremption du bail et la vie d'une commande (30 s). Une limite
plus courte posée dans une transaction l'emporte pour cette transaction."""


class SimulationDatabaseRefusedError(RuntimeError):
    """Démarrage refusé, avec toutes ses raisons."""

    def __init__(self, refusals: Sequence[str]) -> None:
        self.refusals = tuple(refusals)
        super().__init__("base de simulation refusée : " + " ; ".join(refusals))


@dataclass(frozen=True, slots=True)
class DatabaseFacts:
    """Ce que la base dit d'elle-même sous le rôle connecté."""

    database: str
    session_role: str
    current_role: str
    kind: EnvironmentKind | None
    revision: str | None


def read_database_facts(engine: Engine) -> DatabaseFacts:
    with engine.connect() as connection:
        row = connection.execute(text("SELECT current_database() AS db, session_user AS s, current_user AS c")).one()
        kind = read_environment_kind(connection)
        revisions = connection.execute(text("SELECT version_num FROM public.alembic_version")).scalars().all()
    return DatabaseFacts(
        database=str(row.db),
        session_role=str(row.s),
        current_role=str(row.c),
        kind=kind,
        revision=str(revisions[0]) if len(revisions) == 1 else None,
    )


def _settings_refusals(settings: DatabaseSettings, role: str, target: SimulationTarget) -> tuple[str, ...]:
    checks = (
        (settings.host == target.host, "hôte différent de celui de DEV-SIM"),
        (settings.port == target.port, "port différent de celui de DEV-SIM"),
        (settings.database == target.database, "base configurée différente de celle de DEV-SIM"),
        (settings.sslmode == "disable", "sslmode différent de « disable »"),
        (role in SIMULATION_ROLES, "rôle sans connexion ouverte sur DEV-SIM"),
    )
    return tuple(reason for passed, reason in checks if not passed)


def simulation_refusals(
    settings: DatabaseSettings, facts: DatabaseFacts, role: str, *, target: SimulationTarget = DEV_SIM
) -> tuple[str, ...]:
    """Toutes les raisons de refuser ; vide si la base est celle attendue. ``target`` ne sert qu'aux tests sur une base
    jetable ; ``open_simulation_engine`` n'en accepte aucun."""
    checks = (
        (facts.database == target.database, "base connectée différente de celle de DEV-SIM"),
        ((facts.session_role, facts.current_role) == (role, role), "rôle de session différent du rôle attendu"),
        (facts.kind is EnvironmentKind.SIMULATION, "base sans type SIMULATION"),
        (facts.revision == head_revision(), "révision du schéma différente de la tête du code"),
    )
    return _settings_refusals(settings, role, target) + tuple(reason for passed, reason in checks if not passed)


def _connect(settings: DatabaseSettings, role: str) -> Engine:
    return make_engine(settings, role, None)


def connect_with_limits(settings: DatabaseSettings, role: str) -> Engine:
    """Pour le service simulé et le service XM : producteur, API et arrêt d'urgence gardent la connexion ordinaire."""
    return make_engine(settings, role, None, options=SERVICE_LIMITS)


def open_simulation_engine(
    settings: DatabaseSettings,
    role: str,
    *,
    connect: Callable[[DatabaseSettings, str], Engine] = _connect,
    read: Callable[[Engine], DatabaseFacts] = read_database_facts,
) -> Engine:
    """Moteur de DEV-SIM sous ``role``, vérifié avant d'être rendu. Aucun secret n'existe, aucun n'est lu."""
    if refusals := _settings_refusals(settings, role, DEV_SIM):
        raise SimulationDatabaseRefusedError(refusals)
    engine = connect(settings, role)
    try:
        facts = read(engine)
    except Exception as error:
        engine.dispose()
        raise SimulationDatabaseRefusedError((f"lecture impossible ({type(error).__name__})",)) from error
    if refusals := simulation_refusals(settings, facts, role):
        engine.dispose()
        raise SimulationDatabaseRefusedError(refusals)
    return engine


__all__ = [
    "DEV_SIM",
    "SERVICE_LIMITS",
    "SIMULATION_ROLES",
    "DatabaseFacts",
    "SimulationDatabaseRefusedError",
    "SimulationTarget",
    "connect_with_limits",
    "open_simulation_engine",
    "read_database_facts",
    "simulation_refusals",
]
