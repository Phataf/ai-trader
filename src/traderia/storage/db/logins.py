"""Connexion des rôles de service : ouverte ou fermée **un rôle à la fois**, jamais par une migration (décision du
propriétaire du 2026-12-12).

Le serveur ne reçoit jamais un mot de passe en clair, seulement son vérificateur SCRAM-SHA-256 calculé ici. Un
``ALTER ROLE`` qui échoue est recopié en entier par PostgreSQL dans son journal et dans l'erreur rendue au client : le
mot de passe y paraîtrait. L'erreur levée ici ne porte que le rôle et le code SQLSTATE.
"""

from __future__ import annotations

from typing import Final

from sqlalchemy import Connection, text
from sqlalchemy.exc import SQLAlchemyError

from traderia.storage.db.roles import ALL_SERVICE_ROLES

MIN_PASSWORD_CHARS: Final = 32  # « role-secret » en tire 43 ; moins, ou peu varié, trahit une saisie à la main
MIN_PASSWORD_DISTINCT_CHARS: Final = 16


class RoleLoginError(Exception):
    """Connexion d'un rôle non modifiée. Le message ne porte ni mot de passe ni vérificateur."""


def login_states(connection: Connection) -> dict[str, bool]:
    """Rôles de service présents dans la grappe : connexion ouverte ou non."""
    rows = connection.execute(
        text("SELECT rolname, rolcanlogin FROM pg_roles WHERE rolname = ANY(:names)"), {"names": [*ALL_SERVICE_ROLES]}
    )
    return {row.rolname: row.rolcanlogin for row in rows}


def open_login(connection: Connection, role: str, password: str) -> None:
    """Donne la connexion à ce seul rôle."""
    _require_present(connection, role)
    if len(password) < MIN_PASSWORD_CHARS or len(set(password)) < MIN_PASSWORD_DISTINCT_CHARS:
        raise RoleLoginError(f"{role} : secret trop faible, connexion non ouverte")
    _alter(connection, role, f"LOGIN PASSWORD '{_verifier(connection, role, password)}'")


def close_login(connection: Connection, role: str) -> None:
    """Retire la connexion et le mot de passe de ce seul rôle. Les sessions ouvertes demandent ``end_sessions``."""
    _require_present(connection, role)
    _alter(connection, role, "NOLOGIN PASSWORD NULL")


def end_sessions(connection: Connection, role: str) -> int:
    """Termine les sessions du rôle ; à appeler après la validation de ``close_login``."""
    return int(
        connection.execute(
            text(
                "SELECT count(*) FROM (SELECT pg_terminate_backend(pid) AS ended FROM pg_stat_activity "
                "WHERE usename = :role AND pid <> pg_backend_pid()) AS s WHERE ended"
            ),
            {"role": role},
        ).scalar_one()
    )


def _require_present(connection: Connection, role: str) -> None:
    if role not in ALL_SERVICE_ROLES:
        raise RoleLoginError(f"rôle de service inconnu : {role}")
    if role not in login_states(connection):
        raise RoleLoginError(f"{role} : rôle absent de la grappe (migration non appliquée)")


def _verifier(connection: Connection, role: str, password: str) -> str:
    driver = connection.connection.driver_connection
    if driver is None:
        raise RoleLoginError(f"{role} : connexion d'administration fermée")
    verifier: bytes = driver.pgconn.encrypt_password(password.encode(), role.encode(), b"scram-sha-256")
    return verifier.decode("ascii")


def _alter(connection: Connection, role: str, attributes: str) -> None:
    code = None
    try:
        connection.exec_driver_sql(f"ALTER ROLE {role} {attributes}")  # rôle pris dans une liste fermée
    except SQLAlchemyError as error:
        code = getattr(getattr(error, "orig", None), "sqlstate", None) or "inconnu"
    if code is not None:  # hors du bloc except : ni cause ni contexte, qui citent la commande
        raise RoleLoginError(f"{role} : connexion non modifiée (SQLSTATE {code})")
