"""Ce que la base coupe d'elle-même quand un programme se fige (page des deux délais, point 3).

- **Quota** : ``quota_engine`` ouvre une connexion à part. Chaque réservation y est une seule instruction, que la base
  valide elle-même : un programme figé ne garde donc jamais les verrous du quota, communs à tous les comptes. Une
  réservation attend chaque verrou 2 secondes au plus et dure 5 secondes au plus. Au-delà, l'appel n'a pas lieu, c'est
  certain ; cela ne prouve aucune perte du bail et n'exclut jamais le programme.
- **Bail** : jamais par cette connexion. Sans transaction, ``SET LOCAL lock_timeout = 0`` (``budget``) serait sans
  effet : une simple attente passerait pour une perte du bail, et couperait les sorties d'un service sain.
- **Transaction inactive** : sur les connexions de ``tia_exec``, la base ferme celle qui ne demande plus rien pendant
  plus de 5 secondes. Rien de ce qu'elle avait écrit ne reste. Chaque programme pose lui-même cette limite, à
  l'ouverture de sa connexion (``cap_idle_transactions``). Le service XM la relit avant de démarrer ; le service simulé
  la pose seulement. **Un programme qui oublie de la demander n'en a aucune** : un essai tient la liste des fichiers qui
  ouvrent une connexion.

La durée d'une instruction ne compte pas comme une inactivité : une base lente mais saine n'est jamais coupée ainsi.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import timedelta
from typing import Any, Final

from sqlalchemy import Connection, Engine, create_engine, text

from traderia.core.ports import SecretStore
from traderia.storage.db.budget import PgSharedBudget
from traderia.storage.db.settings import DatabaseSettings, role_password, url_for
from traderia.storage.db.simulation import LONGEST_IDLE, cap_idle_transactions

EXEC_ROLE: Final = "tia_exec"
QUOTA_LOCK: Final = timedelta(seconds=2)
QUOTA_STATEMENT: Final = timedelta(seconds=5)
QUOTA_LIMITS: Final = (
    f"-c lock_timeout={QUOTA_LOCK.total_seconds():g}s -c statement_timeout={QUOTA_STATEMENT.total_seconds():g}s"
)
QUOTA_POOL: Final[Mapping[str, Any]] = {"pool_size": 1, "max_overflow": 0, "pool_timeout": QUOTA_LOCK.total_seconds()}
"""**Une seule connexion**, jamais plus : le limiteur d'un compte ne demande qu'une réservation à la fois, et la base
n'accepte qu'un nombre limité de connexions. Déjà prise, elle est attendue 2 secondes, puis l'appel n'a pas lieu."""

LEASE_STATEMENT: Final = timedelta(seconds=10)
"""La plus longue instruction admise sur la connexion du bail, où l'attente d'un verrou n'a pas d'autre borne."""
IDLE_LIMIT: Final = LONGEST_IDLE[EXEC_ROLE]
"""La plus longue inactivité admise au démarrage : celle que chaque connexion demande, écrite à un seul endroit."""

_SETTING = text("SELECT setting::bigint FROM pg_settings WHERE name = :name")
_TRANSACTION = text("SELECT pg_current_xact_id()::text")


class ConnectorLimitError(RuntimeError):
    """Une limite de la base manque, ou une connexion n'est pas la bonne : le service ne démarre pas."""


def committing_itself(engine: Engine) -> Engine:
    """Le même moteur, où la base valide chaque instruction sans attendre le programme."""
    return engine.execution_options(isolation_level="AUTOCOMMIT")


def quota_engine(settings: DatabaseSettings, secrets: SecretStore | None) -> Engine:
    """Moteur réservé à ``PgSharedBudget``. Le bail et le journal gardent le leur."""
    url = url_for(settings, EXEC_ROLE, role_password(secrets, EXEC_ROLE)).update_query_dict({"options": QUOTA_LIMITS})
    opened = create_engine(url, pool_pre_ping=True, hide_parameters=True, **QUOTA_POOL)
    return committing_itself(cap_idle_transactions(opened, EXEC_ROLE))


def check_connections(budget: PgSharedBudget) -> None:
    """Refuse de démarrer si le quota n'a pas sa connexion et ses deux limites, ou si celle du bail n'a pas de borne.
    Tout se lit sur de vraies connexions de ces moteurs."""
    if budget.engine is None:
        raise ConnectorLimitError("quota : aucune connexion à part")
    with budget.engine.connect() as connection:
        _require(connection, "lock_timeout", QUOTA_LOCK, of="quota")
        _require(connection, "statement_timeout", QUOTA_STATEMENT, of="quota")
        if not _commits_itself(connection):
            raise ConnectorLimitError("quota : la base ne valide pas chaque réservation elle-même")
    with budget.lease.engine.connect() as connection:
        _require(connection, "statement_timeout", LEASE_STATEMENT, of="bail")
        if _commits_itself(connection):
            raise ConnectorLimitError("bail : sans transaction, une simple attente passerait pour une perte")


def check_idle_limit(engine: Engine) -> timedelta:
    """Rend la limite d'inactivité que la base applique à ce moteur, ou refuse. À lire sur **chaque** moteur de
    ``tia_exec``, celui du quota compris : chacun la demande pour lui seul."""
    with engine.connect() as connection:
        return _require(connection, "idle_in_transaction_session_timeout", IDLE_LIMIT, of="transaction inactive")


def _require(connection: Connection, name: str, limit: timedelta, *, of: str) -> timedelta:
    """Zéro veut dire, pour PostgreSQL : aucune limite."""
    found = timedelta(milliseconds=connection.execute(_SETTING, {"name": name}).scalar_one())
    if not timedelta(0) < found <= limit:
        raise ConnectorLimitError(
            f"{of} : {name} vaut {found.total_seconds():g} s, attendu entre 0 (exclu) et {limit.total_seconds():g} s"
        )
    return found


def _commits_itself(connection: Connection) -> bool:
    """Deux instructions de suite, deux transactions différentes : la base n'a pas attendu le programme."""
    first = connection.execute(_TRANSACTION).scalar_one()
    return bool(first != connection.execute(_TRANSACTION).scalar_one())


__all__ = [
    "EXEC_ROLE",
    "IDLE_LIMIT",
    "LEASE_STATEMENT",
    "QUOTA_LIMITS",
    "QUOTA_LOCK",
    "QUOTA_POOL",
    "QUOTA_STATEMENT",
    "ConnectorLimitError",
    "check_connections",
    "check_idle_limit",
    "committing_itself",
    "quota_engine",
]
