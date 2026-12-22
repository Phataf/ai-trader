"""Paramètres de connexion PostgreSQL **sans secret** et moteurs SQLAlchemy (ADR 0004, 0029 ; jalon 1.2).

Le mot de passe d'un rôle se lit dans le coffre-fort du compte qui se connecte (port ``SecretStore``, secret
``db.<rôle>`` où ``_`` devient ``-``) ; il ne figure ni dans la configuration, ni dans une URL affichée, ni dans un
journal (``URL.create`` le masque à l'affichage ; ``hide_parameters`` retire les valeurs liées des erreurs).
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import URL, Engine, create_engine

from traderia.config.loading import load_yaml_model
from traderia.core.ports import SecretStore
from traderia.storage.db.roles import ALL_SERVICE_ROLES

ADMIN_ROLE: Final = "traderia"  # super-utilisateur du conteneur de développement, migrations seulement
DEFAULT_SETTINGS_PATH: Final = Path("config/storage/database.yaml")


class DatabaseSecretMissingError(LookupError):
    """Mot de passe du rôle absent du coffre : aucune connexion (échec fermé)."""


class DatabaseSettings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    host: str = "127.0.0.1"
    port: Annotated[int, Field(ge=1, le=65535)] = 5434
    database: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{2,62}$")] = "traderia_dev"
    admin_role: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{2,62}$")] = ADMIN_ROLE
    sslmode: Literal["disable", "prefer", "require", "verify-full"] = "prefer"
    connect_timeout_seconds: Annotated[int, Field(ge=1, le=60)] = 5
    container_name: str = "traderia-pg16"
    login_roles: tuple[str, ...] = ()
    """Seuls rôles de service dont la connexion peut être ouverte (``traderia db role-open``). Vide = aucun."""

    @field_validator("login_roles")
    @classmethod
    def _known_roles(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if unknown := sorted(set(value) - set(ALL_SERVICE_ROLES)):
            raise ValueError(f"rôles de service inconnus : {', '.join(unknown)}")
        return value


def load_database_settings(path: Path = DEFAULT_SETTINGS_PATH) -> DatabaseSettings:
    return load_yaml_model(path, DatabaseSettings)


def secret_name(role: str) -> str:
    """Nom du secret du rôle dans le coffre : ``db.tia-exec`` pour ``tia_exec``."""
    return "db." + role.replace("_", "-")


def url_for(settings: DatabaseSettings, role: str, password: str | None, *, database: str | None = None) -> URL:
    return URL.create(
        "postgresql+psycopg",
        username=role,
        password=password,
        host=settings.host,
        port=settings.port,
        database=database or settings.database,
        query={"sslmode": settings.sslmode, "connect_timeout": str(settings.connect_timeout_seconds)},
    )


def role_password(secrets: SecretStore | None, role: str) -> str | None:
    """Mot de passe du rôle lu dans le coffre ; ``None`` seulement si aucun coffre n'est donné (authentification
    locale sans mot de passe d'une base jetable de test, jamais en exploitation)."""
    if secrets is None:
        return None
    name = secret_name(role)
    if not secrets.exists(name):
        raise DatabaseSecretMissingError(f"secret « {name} » absent du coffre : connexion refusée")
    value = secrets.get(name).reveal()
    return value if isinstance(value, str) else value.decode("utf-8")


def make_engine(
    settings: DatabaseSettings,
    role: str,
    secrets: SecretStore | None,
    *,
    database: str | None = None,
    options: str | None = None,
) -> Engine:
    """``options`` : réglages de session remis au serveur à la connexion ; aucun par défaut."""
    url = url_for(settings, role, role_password(secrets, role), database=database)
    if options is not None:
        url = url.update_query_dict({"options": options})
    return create_engine(url, pool_pre_ping=True, hide_parameters=True, pool_size=5, max_overflow=5)
