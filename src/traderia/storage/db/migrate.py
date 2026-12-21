"""Migrations Alembic lancées par programme, avec une connexion du rôle d'administration (jalon 1.2, AC1-06)."""

from __future__ import annotations

from pathlib import Path
from typing import Final

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine

from traderia.core.provenance import EnvironmentKind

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


def head_revision() -> str:
    """Tête unique des migrations du code présent ; plusieurs têtes ou aucune : erreur d'Alembic ou ``RuntimeError``."""
    head = ScriptDirectory(str(MIGRATIONS_DIR)).get_current_head()
    if head is None:
        raise RuntimeError("aucune migration dans le code")
    return head
