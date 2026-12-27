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

from collections.abc import Callable, Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass
from datetime import timedelta
from typing import Final, cast

from sqlalchemy import Connection, Engine, event, text
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.exc import SQLAlchemyError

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

LONGEST_WAITS: Final[Mapping[str, timedelta]] = {
    "lock_timeout": timedelta(seconds=5),
    "statement_timeout": timedelta(seconds=10),
}
"""Les mêmes, telles que le serveur doit les rendre. Un essai compare les deux textes."""

LONGEST_IDLE: Final[Mapping[str, timedelta]] = {
    "tia_exec": timedelta(seconds=5),
    "tia_control": timedelta(seconds=60),
}
"""Transaction restée ouverte sans rien demander : la base la ferme au plus tard après cette durée (ADR 0056, § 3). Sans
elle, un programme figé garde ses verrous sans fin, et retient les fermetures d'un autre.

``tia_exec`` n'attend jamais autre chose que la base pendant une transaction. ``tia_control`` lit ailleurs pendant qu'il
signe une fermeture : trop courte, sa limite la couperait à tort. Ses 60 secondes valent **à condition qu'aucune
fermeture ne soit coupée** : seul un essai sur PostgreSQL peut le montrer."""

_IDLE: Final = "idle_in_transaction_session_timeout"
_WAITS: Final = text("SELECT name, setting FROM pg_settings WHERE name = ANY(:names) AND unit = 'ms'")
_NEVER_ENDS: Final = timedelta(0)  # pour PostgreSQL, zéro veut dire : attendre sans fin
_WRONG_REVISION: Final = "révision du schéma différente de la tête du code"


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
        revision = _revision(connection)
    return DatabaseFacts(
        database=str(row.db),
        session_role=str(row.s),
        current_role=str(row.c),
        kind=kind,
        revision=revision,
    )


def _revision(connection: Connection) -> str | None:
    revisions = connection.execute(text("SELECT version_num FROM public.alembic_version")).scalars().all()
    return str(revisions[0]) if len(revisions) == 1 else None


def read_revision(engine: Engine) -> str | None:
    with engine.connect() as connection:
        return _revision(connection)


def reread_limits(role: str) -> Mapping[str, timedelta]:
    """Tout ce que le service XM relit sur la connexion de ce rôle avant de démarrer."""
    return {**LONGEST_WAITS, _IDLE: LONGEST_IDLE[role]}


def read_waits(engine: Engine) -> Mapping[str, timedelta]:
    """Les limites de durée telles que le serveur les applique à cette connexion."""
    with engine.connect() as connection:
        rows = connection.execute(_WAITS, {"names": [*LONGEST_WAITS, _IDLE]}).all()
    return {str(row.name): timedelta(milliseconds=int(row.setting)) for row in rows}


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
        (facts.revision == head_revision(), _WRONG_REVISION),
    )
    return _settings_refusals(settings, role, target) + tuple(reason for passed, reason in checks if not passed)


def _asked[T](engine: Engine, read: Callable[[Engine], T]) -> T:
    try:
        return read(engine)
    except SQLAlchemyError as error:
        raise SimulationDatabaseRefusedError((f"lecture impossible ({type(error).__name__})",)) from error


def require_code_version(engine: Engine, *, read: Callable[[Engine], str | None] = read_revision) -> None:
    """Le schéma est celui du code. ``engine`` : sous un rôle qui a reçu le droit de lire la révision."""
    if _asked(engine, read) != head_revision():
        raise SimulationDatabaseRefusedError((_WRONG_REVISION,))


def require_service_limits(
    engine: Engine,
    *,
    longest: Mapping[str, timedelta],
    read: Callable[[Engine], Mapping[str, timedelta]] = read_waits,
) -> None:
    """Cette connexion porte les limites de durée du service, ou de plus courtes. Elles se relisent là où le serveur
    les applique : une connexion peut les avoir demandées et ne pas les avoir."""
    waits = _asked(engine, read)
    refusals = [
        f"{name} absent ou plus long que permis"
        for name, limit in longest.items()
        if not _NEVER_ENDS < waits.get(name, _NEVER_ENDS) <= limit
    ]
    if refusals:
        raise SimulationDatabaseRefusedError(refusals)


def _connect(settings: DatabaseSettings, role: str) -> Engine:
    return make_engine(settings, role, None)


def connect_with_limits(settings: DatabaseSettings, role: str) -> Engine:
    """Pour le service simulé et le service XM : producteur, API et arrêt d'urgence gardent la connexion ordinaire."""
    return make_engine(settings, role, None, options=SERVICE_LIMITS)


def cap_idle_transactions(engine: Engine, role: str) -> Engine:
    """Rend ce moteur ; chacune de ses connexions neuves porte au plus la durée de ``LONGEST_IDLE`` pour ce rôle. **Une
    limite déjà en place et plus courte n'est jamais allongée** : une option de connexion, elle, l'aurait remplacée.

    À appeler avant toute lecture : une connexion déjà ouverte ne la reçoit pas."""
    longest = LONGEST_IDLE[role]

    def cap(connection: DBAPIConnection, _record: object) -> None:
        with closing(connection.cursor()) as cursor:
            cursor.execute("SELECT setting FROM pg_settings WHERE name = %s", (_IDLE,))
            in_place = timedelta(milliseconds=int(cast(tuple[str], cursor.fetchone())[0]))
            if not _NEVER_ENDS < in_place <= longest:
                cursor.execute("SELECT set_config(%s, %s, false)", (_IDLE, str(longest // timedelta(milliseconds=1))))
        connection.commit()  # sinon le réglage tomberait avec la transaction

    event.listen(engine, "connect", cap)
    return engine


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
    "LONGEST_IDLE",
    "LONGEST_WAITS",
    "SERVICE_LIMITS",
    "SIMULATION_ROLES",
    "DatabaseFacts",
    "SimulationDatabaseRefusedError",
    "SimulationTarget",
    "cap_idle_transactions",
    "connect_with_limits",
    "open_simulation_engine",
    "read_database_facts",
    "read_revision",
    "read_waits",
    "require_code_version",
    "require_service_limits",
    "reread_limits",
    "simulation_refusals",
]
