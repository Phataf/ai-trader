"""Migrations Alembic lancées par programme, avec une connexion du rôle d'administration (jalon 1.2, AC1-06)."""

from __future__ import annotations

from pathlib import Path
from typing import Final

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from sqlalchemy import Connection, Engine, text

from traderia.core.provenance import EnvironmentKind
from traderia.storage.db.roles import ALL_SERVICE_ROLES

MIGRATIONS_DIR: Final = Path(__file__).resolve().parent / "migrations"


def _config(connection: Connection, environment_kind: EnvironmentKind | None = None) -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.attributes["connection"] = connection
    if environment_kind is not None:
        config.attributes["environment_kind"] = EnvironmentKind(environment_kind).value
    return config


def upgrade(engine: Engine, revision: str = "head", *, environment_kind: EnvironmentKind | None = None) -> None:
    """Applique les migrations. ``environment_kind`` n'est lu que par la migration 0003, qui l'inscrit une fois pour
    toutes (ADR 0034 § 3) ; une base déjà au-delà l'ignore."""
    with engine.begin() as connection:
        command.upgrade(_config(connection, environment_kind), revision)


def downgrade(engine: Engine, revision: str) -> None:
    with engine.begin() as connection:
        command.downgrade(_config(connection), revision)


def current_revision(engine: Engine) -> str | None:
    with engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def set_login_passwords(engine: Engine, passwords: dict[str, str]) -> list[str]:
    """Donne la connexion aux rôles de service dont le mot de passe est fourni (lu dans le coffre par l'appelant).
    Le mot de passe passe en paramètre de ``format`` côté serveur, jamais dans un journal ni dans une erreur."""
    done: list[str] = []
    with engine.begin() as connection:
        for role, password in sorted(passwords.items()):
            if role not in ALL_SERVICE_ROLES:
                raise ValueError(f"rôle de service inconnu : {role}")
            connection.execute(
                text("SELECT set_config('traderia.pw', :pw, true)"), {"pw": password}
            )  # valeur locale à la transaction
            connection.execute(
                text(
                    "DO $$ BEGIN EXECUTE format('ALTER ROLE %I LOGIN PASSWORD %L', "
                    f"'{role}', current_setting('traderia.pw')); END $$"
                )
            )
            done.append(role)
        connection.execute(text("SELECT set_config('traderia.pw', '', true)"))
    return done
