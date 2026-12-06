"""CLI ``traderia db`` : PostgreSQL 16 de développement dans Docker (ADR 0029, jalon 1.2).

- ``secrets-init`` crée, pour chaque rôle sans secret, un mot de passe aléatoire **dans le coffre** du compte courant ;
  il n'est jamais affiché, saisi, passé en argument ni écrit dans un fichier du dépôt.
- ``up`` vérifie que le port est libre (ou déjà tenu par le conteneur du projet), puis démarre le conteneur ; le mot
  de passe d'administration passe seulement par l'environnement du processus ``docker compose``. Limite connue :
  Docker le garde dans la configuration du conteneur (``docker inspect``), accessible aux seuls administrateurs de
  Docker du poste ; le conteneur n'écoute que sur 127.0.0.1.
- ``stop`` arrête le conteneur sans toucher au volume ; aucune commande n'efface le volume.
- ``migrate`` applique les migrations, puis ouvre la connexion des rôles de service dont le secret existe.
"""

from __future__ import annotations

import os
import secrets as random
import shutil
import socket
import subprocess
import time
from pathlib import Path
from typing import Annotated, Final, Literal

import typer

from traderia.storage.db import migrate as migrations
from traderia.storage.db.roles import SERVICE_ROLES
from traderia.storage.db.settings import (
    DatabaseSecretMissingError,
    DatabaseSettings,
    load_database_settings,
    make_engine,
    role_password,
    secret_name,
)
from traderia.vault import open_secret_store
from traderia.vault.stores import WritableSecretStore

COMPOSE_FILE: Final = Path("ops/dev/docker-compose.yml")

db_app = typer.Typer(no_args_is_help=True, help="PostgreSQL 16 de développement (Docker, port 5434).")

SettingsOption = Annotated[Path, typer.Option("--settings", help="Paramètres sans secret.")]
StoreOption = Annotated[Literal["auto", "keyring", "dpapi-file"], typer.Option("--store")]
DirOption = Annotated[Path, typer.Option("--dir", help="Répertoire du repli DPAPI.")]


def _fail(message: str) -> typer.Exit:
    typer.echo(f"Refus : {message}", err=True)
    return typer.Exit(1)


def _store(store: str, directory: Path) -> WritableSecretStore:
    return open_secret_store(store, directory)[1]  # type: ignore[arg-type]


def _docker() -> str:
    found = shutil.which("docker")
    if found is None:
        raise _fail("Docker introuvable")
    return found


def container_state(settings: DatabaseSettings) -> str | None:
    """État du conteneur du projet (``running``, ``exited``…) ou ``None`` s'il n'existe pas."""
    result = subprocess.run(  # noqa: S603 - commande fixe, nom de conteneur issu de la configuration validée
        [_docker(), "inspect", "--format", "{{.State.Status}}", settings.container_name],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() or None if result.returncode == 0 else None


def port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(1.0)
        return probe.connect_ex((host, port)) == 0


@db_app.command("secrets-init")
def secrets_init(
    store: StoreOption = "auto",
    directory: DirOption = Path("vault"),
    settings_path: SettingsOption = Path("config/storage/database.yaml"),
) -> None:
    """Crée dans le coffre un mot de passe aléatoire pour chaque rôle qui n'en a pas (jamais affiché)."""
    settings = load_database_settings(settings_path)
    target = _store(store, directory)
    for role in (settings.admin_role, *SERVICE_ROLES):
        name = secret_name(role)
        if target.exists(name):
            typer.echo(f"{name} : déjà présent, conservé")
            continue
        from traderia.core.ports import SecretValue  # noqa: PLC0415

        target.set(name, SecretValue(random.token_urlsafe(32)))
        typer.echo(f"{name} : créé")


@db_app.command("up")
def up(
    store: StoreOption = "auto",
    directory: DirOption = Path("vault"),
    settings_path: SettingsOption = Path("config/storage/database.yaml"),
) -> None:
    """Démarre le conteneur PostgreSQL 16 du projet (port vérifié d'abord)."""
    settings = load_database_settings(settings_path)
    state = container_state(settings)
    if state == "running":
        typer.echo(f"{settings.container_name} déjà en marche.")
        return
    if port_in_use(settings.port):
        raise _fail(f"le port {settings.port} est déjà utilisé par un autre programme : rien n'est démarré")
    try:
        password = role_password(_store(store, directory), settings.admin_role)
    except DatabaseSecretMissingError as exc:
        raise _fail(f"{exc} (lancez « traderia db secrets-init »)") from exc
    env = {**os.environ, "TRADERIA_PG_PASSWORD": password or "", "TRADERIA_PG_PORT": str(settings.port)}
    result = subprocess.run(  # noqa: S603 - commande fixe
        [_docker(), "compose", "-f", str(COMPOSE_FILE), "up", "-d"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        raise _fail("docker compose a échoué : " + result.stderr.strip()[-400:])
    for _ in range(60):
        health = subprocess.run(  # noqa: S603 - commande fixe
            [_docker(), "inspect", "--format", "{{.State.Health.Status}}", settings.container_name],
            capture_output=True,
            text=True,
            check=False,
        ).stdout.strip()
        if health == "healthy":
            typer.echo(f"{settings.container_name} en marche sur 127.0.0.1:{settings.port}.")
            return
        time.sleep(1)
    raise _fail("le conteneur n'est pas devenu disponible en 60 secondes")


@db_app.command("stop")
def stop(settings_path: SettingsOption = Path("config/storage/database.yaml")) -> None:
    """Arrête le conteneur ; le volume et les données restent."""
    settings = load_database_settings(settings_path)
    result = subprocess.run(  # noqa: S603 - commande fixe
        [_docker(), "stop", settings.container_name], capture_output=True, text=True, check=False
    )
    if result.returncode != 0:
        raise _fail(result.stderr.strip()[-400:])
    typer.echo(f"{settings.container_name} arrêté (volume conservé).")


@db_app.command("migrate")
def migrate(
    revision: str = "head",
    store: StoreOption = "auto",
    directory: DirOption = Path("vault"),
    settings_path: SettingsOption = Path("config/storage/database.yaml"),
) -> None:
    """Applique les migrations puis ouvre la connexion des rôles de service dont le secret existe."""
    settings = load_database_settings(settings_path)
    secrets = _store(store, directory)
    try:
        engine = make_engine(settings, settings.admin_role, secrets)
    except DatabaseSecretMissingError as exc:
        raise _fail(str(exc)) from exc
    try:
        migrations.upgrade(engine, revision)
        passwords = {
            role: value
            for role in SERVICE_ROLES
            if secrets.exists(secret_name(role)) and (value := role_password(secrets, role))
        }
        opened = migrations.set_login_passwords(engine, passwords)
        typer.echo(f"Révision : {migrations.current_revision(engine)} ; rôles ouverts : {', '.join(opened) or 'aucun'}")
    finally:
        engine.dispose()


@db_app.command("status")
def status(
    store: StoreOption = "auto",
    directory: DirOption = Path("vault"),
    settings_path: SettingsOption = Path("config/storage/database.yaml"),
) -> None:
    """État du conteneur et révision du schéma."""
    settings = load_database_settings(settings_path)
    typer.echo(f"Conteneur {settings.container_name} : {container_state(settings) or 'absent'}")
    if container_state(settings) != "running":
        return
    engine = make_engine(settings, settings.admin_role, _store(store, directory))
    try:
        typer.echo(f"Révision du schéma : {migrations.current_revision(engine) or 'aucune'}")
    finally:
        engine.dispose()
