"""Connexion d'un seul rôle : vérificateur SCRAM, aucun autre rôle touché, aucun mot de passe dans une erreur. Les
rôles appartiennent à la grappe : chaque essai se fait dans une transaction toujours annulée."""

from __future__ import annotations

import base64
import hashlib
import hmac
from collections.abc import Iterator
from contextlib import contextmanager

import pytest
from sqlalchemy import Connection, text

from tests.pg_support import PgTestDatabase
from traderia.storage.db import logins
from traderia.storage.db import roles as r

pytestmark = pytest.mark.integration

PASSWORD = "canary-0123456789-abcdefghijklmnopqrstuvwxyz"


@contextmanager
def undone(db: PgTestDatabase) -> Iterator[Connection]:
    with db.engine.connect() as connection:
        transaction = connection.begin()
        try:
            yield connection
        finally:
            transaction.rollback()


def stored(connection: Connection) -> dict[str, tuple[bool, str | None]]:
    rows = connection.execute(
        text("SELECT rolname, rolcanlogin, rolpassword FROM pg_authid WHERE rolname LIKE 'tia\\_%'")
    )
    return {row.rolname: (row.rolcanlogin, row.rolpassword) for row in rows}


def verifies(verifier: str, password: str) -> bool:
    """Recalcule les clés (RFC 5802) : un texte mal formé serait pris par PostgreSQL pour un mot de passe en clair."""
    method, salted, keys = verifier.split("$")
    rounds, salt = salted.split(":")
    derived = hashlib.pbkdf2_hmac("sha256", password.encode(), base64.b64decode(salt), int(rounds))
    stored_key = hashlib.sha256(hmac.digest(derived, b"Client Key", "sha256")).digest()
    server_key = hmac.digest(derived, b"Server Key", "sha256")
    return method == "SCRAM-SHA-256" and keys == ":".join(
        base64.b64encode(key).decode() for key in (stored_key, server_key)
    )


def test_opening_and_closing_touch_one_role_and_store_only_a_verifier(pg_db: PgTestDatabase) -> None:
    with undone(pg_db) as connection:
        before = stored(connection)
        logins.open_login(connection, "tia_ui", PASSWORD)
        after = stored(connection)
        can_login, verifier = after["tia_ui"]
        assert can_login and verifier is not None and PASSWORD not in verifier
        assert verifies(verifier, PASSWORD) and not verifies(verifier, PASSWORD + "x")
        assert {k: v for k, v in after.items() if k != "tia_ui"} == {k: v for k, v in before.items() if k != "tia_ui"}
        assert logins.login_states(connection)["tia_ui"]
        logins.close_login(connection, "tia_ui")
        closed = stored(connection)
        assert closed["tia_ui"] == (False, None)
        assert {k: v for k, v in closed.items() if k != "tia_ui"} == {k: v for k, v in before.items() if k != "tia_ui"}


def test_unknown_absent_or_weak_is_refused(pg_db: PgTestDatabase, monkeypatch: pytest.MonkeyPatch) -> None:
    with undone(pg_db) as connection:
        for role, password, match in (
            ("tia_owner", PASSWORD, "inconnu"),
            ("tia_ui", "short", "trop faible"),
            ("tia_ui", "x" * 43, "trop faible"),
        ):
            with pytest.raises(logins.RoleLoginError, match=match):
                logins.open_login(connection, role, password)
        monkeypatch.setattr(logins, "ALL_SERVICE_ROLES", {**r.ALL_SERVICE_ROLES, "tia_not_there": "essai"})
        with pytest.raises(logins.RoleLoginError, match="absent de la grappe"):
            logins.open_login(connection, "tia_not_there", PASSWORD)


def test_a_failure_carries_neither_password_nor_verifier(pg_db: PgTestDatabase) -> None:
    """Commande refusée par le serveur (rôle sans droit) : PostgreSQL la recopie, notre erreur non."""
    with undone(pg_db) as connection:
        connection.execute(text("SET LOCAL ROLE tia_ui"))
        with pytest.raises(logins.RoleLoginError, match="SQLSTATE 42501") as refused:
            logins.open_login(connection, "tia_ui", PASSWORD)
    assert refused.value.__cause__ is None and refused.value.__context__ is None
    assert PASSWORD not in str(refused.value) and "SCRAM" not in str(refused.value)
