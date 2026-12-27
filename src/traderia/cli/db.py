"""CLI ``traderia db`` : PostgreSQL 16 de développement dans Docker (ADR 0029, jalon 1.2).

- ``role-secret`` crée le mot de passe aléatoire **d'un seul rôle** dans le coffre du compte courant ; il n'est jamais
  affiché, saisi, passé en argument ni écrit dans un fichier du dépôt. Elle n'ouvre aucune connexion.
- ``role-open`` et ``role-close`` ouvrent ou ferment la connexion **d'un seul rôle** ; ``role-open`` n'accepte que les
  rôles de ``login_roles`` (``config/storage/database.yaml``).
- ``up`` vérifie que le port est libre (ou déjà tenu par le conteneur du projet), puis démarre le conteneur ; le mot
  de passe d'administration passe seulement par l'environnement du processus ``docker compose``. Limite connue :
  Docker le garde dans la configuration du conteneur (``docker inspect``), accessible aux seuls administrateurs de
  Docker du poste ; le conteneur n'écoute que sur 127.0.0.1.
- ``stop`` arrête le conteneur sans toucher au volume ; aucune commande n'efface le volume.
- ``migrate`` applique les migrations et n'ouvre aucune connexion.
- ``backup``, ``restore``, ``verify`` : sauvegarde jamais écrasée, restauration dans une base neuve, vérification
  complète ; ``ckpt-keygen`` et ``checkpoint`` : points de contrôle signés déposés hors du poste (ADR 0033).
"""

from __future__ import annotations

import os
import secrets as random
import shutil
import socket
import subprocess
import time
from collections.abc import Callable, Mapping
from datetime import datetime
from pathlib import Path
from typing import Annotated, Final, Literal

import typer
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from sqlalchemy import Engine

from traderia.config import DocumentRefusedError, load_public_keys, verify_document
from traderia.core.contracts import GlobalLossBudget, Mandate, SignedEnvelope
from traderia.core.contracts.base import ContractModel
from traderia.core.ports import CheckedClock, SecretValue, SystemClock
from traderia.core.provenance import EnvironmentKind
from traderia.core.signing import SignatureError
from traderia.storage.chained_log import ChainIntegrityError, Record
from traderia.storage.checkpoints import (
    KEY_ID_PATTERN,
    CheckpointError,
    DirectoryCheckpointSink,
    FreshnessPolicy,
    ensure_distinct_keys,
    load_checkpoint_public_keys,
    private_key_from_secret,
    private_key_to_secret,
    public_key_text,
)
from traderia.storage.db import logins
from traderia.storage.db import migrate as migrations
from traderia.storage.db.backup import (
    BackupError,
    DockerTools,
    backup,
    publish_checkpoints,
    read_manifest,
    restore,
    verify_database,
)
from traderia.storage.db.settings import (
    DatabaseSecretMissingError,
    DatabaseSettings,
    load_database_settings,
    make_engine,
    role_password,
    secret_name,
)
from traderia.storage.db.streams import ChainBusyError, PgChainedStream, import_chained_log
from traderia.storage.db.truth import CATEGORIES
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


RoleArgument = Annotated[str, typer.Argument(help="Un seul rôle, par exemple tia_ui.")]


@db_app.command("role-secret")
def role_secret(
    role: RoleArgument,
    *,
    replace: Annotated[bool, typer.Option("--replace", help="Remplace un secret existant (confirmation).")] = False,
    store: StoreOption = "auto",
    directory: DirOption = Path("vault"),
    settings_path: SettingsOption = Path("config/storage/database.yaml"),
) -> None:
    """Crée dans le coffre le mot de passe aléatoire d'un seul rôle (jamais affiché). N'ouvre aucune connexion."""
    settings = load_database_settings(settings_path)
    is_admin = role == settings.admin_role
    if not is_admin and role not in settings.login_roles:
        raise _fail(f"« {role} » n'est pas un rôle autorisé à se connecter (login_roles) : aucun secret créé")
    target = _store(store, directory)
    name = secret_name(role)
    if target.exists(name):
        if not replace:
            typer.echo(f"{name} : déjà présent, conservé")
            return
        if is_admin:
            raise _fail("le secret d'administration ne se remplace pas ici : la base garderait l'ancien")
        typer.confirm(f"Remplacer {name} ? La base garde l'ancien jusqu'à « role-open {role} »", abort=True)
    target.set(name, SecretValue(random.token_urlsafe(32)))
    typer.echo(f"{name} : créé ; aucune connexion ouverte")


@db_app.command("role-open")
def role_open(
    role: RoleArgument,
    store: StoreOption = "auto",
    directory: DirOption = Path("vault"),
    settings_path: SettingsOption = Path("config/storage/database.yaml"),
) -> None:
    """Ouvre la connexion d'un seul rôle autorisé, avec le secret du coffre. Aucun autre rôle n'est touché."""
    settings = load_database_settings(settings_path)
    if role not in settings.login_roles:
        raise _fail(f"« {role} » n'est pas un rôle autorisé à se connecter (login_roles) : connexion non ouverte")
    secrets = _store(store, directory)
    try:
        password = role_password(secrets, role)
        engine = make_engine(settings, settings.admin_role, secrets)
    except DatabaseSecretMissingError as exc:
        raise _fail(str(exc)) from exc
    if password is None:
        raise _fail(f"{role} : aucun mot de passe dans le coffre")
    try:
        with engine.begin() as connection:
            logins.open_login(connection, role, password)
            states = logins.login_states(connection)
    except logins.RoleLoginError as exc:
        raise _fail(str(exc)) from exc
    finally:
        engine.dispose()
    _echo_states(states)


@db_app.command("role-close")
def role_close(
    role: RoleArgument,
    store: StoreOption = "auto",
    directory: DirOption = Path("vault"),
    settings_path: SettingsOption = Path("config/storage/database.yaml"),
) -> None:
    """Ferme la connexion d'un seul rôle et termine ses sessions ; permis pour tout rôle de service."""
    settings = load_database_settings(settings_path)
    try:
        engine = make_engine(settings, settings.admin_role, _store(store, directory))
    except DatabaseSecretMissingError as exc:
        raise _fail(str(exc)) from exc
    try:
        with engine.begin() as connection:
            logins.close_login(connection, role)
            states = logins.login_states(connection)
        with engine.begin() as connection:  # fermeture validée : aucune session nouvelle ne peut s'ouvrir
            ended = logins.end_sessions(connection, role)
    except logins.RoleLoginError as exc:
        raise _fail(str(exc)) from exc
    finally:
        engine.dispose()
    typer.echo(f"{role} : connexion fermée, {ended} session(s) terminée(s)")
    _echo_states(states)


def _echo_states(states: Mapping[str, bool]) -> None:
    opened = sorted(role for role, can_login in states.items() if can_login)
    closed = sorted(role for role, can_login in states.items() if not can_login)
    typer.echo(f"Connexions ouvertes : {', '.join(opened) or 'aucune'} ; fermées : {', '.join(closed) or 'aucune'}")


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
        raise _fail(f"{exc} (lancez « traderia db role-secret {settings.admin_role} »)") from exc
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
    environment_kind: Annotated[
        Literal["OPERATIONAL", "SIMULATION"] | None,
        typer.Option(
            "--environment-kind",
            help="Type de la base, inscrit une fois par la migration 0003 et jamais modifiable (ADR 0034).",
        ),
    ] = None,
    store: StoreOption = "auto",
    directory: DirOption = Path("vault"),
    settings_path: SettingsOption = Path("config/storage/database.yaml"),
) -> None:
    """Applique les migrations. N'ouvre aucune connexion : « role-open », un rôle à la fois."""
    settings = load_database_settings(settings_path)
    secrets = _store(store, directory)
    try:
        engine = make_engine(settings, settings.admin_role, secrets)
    except DatabaseSecretMissingError as exc:
        raise _fail(str(exc)) from exc
    try:
        kind = None if environment_kind is None else EnvironmentKind(environment_kind)
        migrations.upgrade(engine, revision, environment_kind=kind)
        typer.echo(f"Révision : {migrations.current_revision(engine)} ; aucune connexion de rôle modifiée")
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


# --- sauvegarde, restauration, vérification, points de contrôle signés (ADR 0033) --------------------------------

CHECKPOINT_KEYS: Final = Path("config/keys/checkpoint")
SIGNER_KEYS: Final = Path("config/keys")
FRESHNESS_CONFIG: Final = Path("config/storage/checkpoints.yaml")
SinkOption = Annotated[
    list[Path] | None,
    typer.Option("--sink", help="Dépôt de points de contrôle sur le poste (autre volume) ; répétable."),
]
OffsiteOption = Annotated[
    list[Path] | None,
    typer.Option(
        "--offsite-sink",
        help="Dépôt INDÉPENDANT (support hors du poste, non réinscriptible par lui) : référence de fraîcheur.",
    ),
]


def load_freshness(path: Path = FRESHNESS_CONFIG) -> FreshnessPolicy:
    """Règle de fraîcheur des points de contrôle (sans secret) ; valeurs par défaut si le fichier manque."""
    if not path.exists():
        return FreshnessPolicy()
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    allowed = {"max_age_hours", "min_offsite_sinks", "max_future_skew_minutes"}
    if not isinstance(data, dict) or set(data) - allowed:
        raise _fail(f"{path} : champs attendus {sorted(allowed)}")
    policy = FreshnessPolicy(**{k: int(v) for k, v in data.items()})
    if policy.max_age_hours < 1 or policy.min_offsite_sinks < 1:
        raise _fail(f"{path} : max_age_hours et min_offsite_sinks valent au moins 1")
    return policy


def _distinct_keys(checkpoint_dir: Path, signer_dir: Path) -> None:
    """La clé des points de contrôle n'est ni celle du propriétaire ni celle de la porte statistique."""
    if checkpoint_dir.exists() and signer_dir.exists():
        try:
            ensure_distinct_keys(load_checkpoint_public_keys(checkpoint_dir), load_public_keys(signer_dir))
        except CheckpointError as exc:
            raise _fail(str(exc)) from exc


def _outside_repository(path: Path, what: str) -> Path:
    resolved = path.resolve()
    for parent in (resolved, *resolved.parents):
        if (parent / ".git").exists():
            raise _fail(f"{what} dans un dépôt git refusé : {resolved}")
    return resolved


def _sinks(paths: list[Path] | None, offsite: list[Path] | None = None) -> list[DirectoryCheckpointSink]:
    controlled = [Path.cwd()]
    return [
        DirectoryCheckpointSink(
            _outside_repository(p, "dépôt de points de contrôle"), controlled=controlled, offsite=independent
        )
        for independent, group in ((False, paths), (True, offsite))
        for p in group or []
    ]


def _admin_engine(settings: DatabaseSettings, store: str, directory: Path, database: str | None = None) -> Engine:
    try:
        return make_engine(settings, settings.admin_role, _store(store, directory), database=database)
    except DatabaseSecretMissingError as exc:
        raise _fail(str(exc)) from exc


@db_app.command("ckpt-keygen")
def ckpt_keygen(
    key_id: Annotated[str, typer.Option("--key-id", help="Identifiant ckpt-..., par exemple ckpt-2026-12.")],
    store: StoreOption = "auto",
    directory: DirOption = Path("vault"),
    public_dir: Annotated[Path, typer.Option("--public-dir")] = CHECKPOINT_KEYS,
) -> None:
    """Crée la clé de signature des points de contrôle : privée dans le coffre (jamais affichée), publique dans
    ``config/keys/checkpoint``. Une clé existante n'est jamais remplacée."""
    if not KEY_ID_PATTERN.fullmatch(key_id):
        raise _fail("identifiant attendu : ckpt-<minuscules, chiffres, tirets>")
    target = _store(store, directory)
    name = f"ckpt.{key_id}"
    public = public_dir / f"{key_id}.pub"
    if target.exists(name) or public.exists():
        raise _fail(f"{key_id} existe déjà : jamais remplacée")
    key = Ed25519PrivateKey.generate()
    public_dir.mkdir(parents=True, exist_ok=True)
    if SIGNER_KEYS.exists():
        ensure_distinct_keys({key_id: key.public_key()}, load_public_keys(SIGNER_KEYS))
    target.set(name, SecretValue(private_key_to_secret(key)))
    public.write_text(public_key_text(key) + "\n", encoding="ascii")
    typer.echo(f"{key_id} : clé privée dans le coffre ({name}), clé publique {public.as_posix()}")


@db_app.command("checkpoint")
def checkpoint(  # noqa: PLR0917 - options de la ligne de commande
    key_id: Annotated[str, typer.Option("--key-id")],
    sink: SinkOption = None,
    offsite_sink: OffsiteOption = None,
    store: StoreOption = "auto",
    directory: DirOption = Path("vault"),
    settings_path: SettingsOption = Path("config/storage/database.yaml"),
) -> None:
    """Signe la tête de chaque chaîne et chaque preuve de migration, et les dépose dans les dépôts. Un recul est
    refusé (base restaurée ?)."""
    if not sink and not offsite_sink:
        raise _fail("au moins un dépôt (--sink ou --offsite-sink)")
    _distinct_keys(CHECKPOINT_KEYS, SIGNER_KEYS)
    settings = load_database_settings(settings_path)
    secrets = _store(store, directory)
    name = f"ckpt.{key_id}"
    if not secrets.exists(name):
        raise _fail(f"clé {key_id} absente du coffre")
    value = secrets.get(name).reveal()
    key = private_key_from_secret(value if isinstance(value, str) else value.decode("ascii"))
    engine = _admin_engine(settings, store, directory)
    try:
        count = publish_checkpoints(
            engine, _sinks(sink, offsite_sink), key=key, key_id=key_id, taken_at=CheckedClock(SystemClock()).now()
        )
    except CheckpointError as exc:
        raise _fail(f"point de contrôle refusé : {exc}") from exc
    finally:
        engine.dispose()
    typer.echo(f"{count} point(s) de contrôle déposé(s)")


@db_app.command("backup")
def backup_command(
    out: Annotated[Path, typer.Option("--out", help="Dossier de sauvegarde, hors dépôt git.")],
    store: StoreOption = "auto",
    directory: DirOption = Path("vault"),
    settings_path: SettingsOption = Path("config/storage/database.yaml"),
) -> None:
    """Sauvegarde complète (pg_dump du conteneur), empreinte et manifeste ; rien n'est jamais écrasé ni supprimé."""
    settings = load_database_settings(settings_path)
    target = _outside_repository(out, "dossier de sauvegarde")
    engine = _admin_engine(settings, store, directory)
    try:
        made = backup(
            engine,
            DockerTools(settings.container_name, settings.admin_role),
            settings.database,
            target,
            taken_at=CheckedClock(SystemClock()).now(),
        )
    except BackupError as exc:
        raise _fail(str(exc)) from exc
    finally:
        engine.dispose()
    typer.echo(f"Sauvegarde : {made.dump}\nManifeste : {made.manifest}\nSHA-256 : {made.sha256}")


@db_app.command("restore")
def restore_command(
    manifest: Annotated[Path, typer.Argument(help="Manifeste *.manifest.json de la sauvegarde.")],
    into: Annotated[str, typer.Option("--into", help="Base NEUVE de destination (jamais la base en service).")],
    store: StoreOption = "auto",
    directory: DirOption = Path("vault"),
    settings_path: SettingsOption = Path("config/storage/database.yaml"),
) -> None:
    """Restaure dans une base neuve après vérification de l'empreinte ; la bascule reste un geste du propriétaire."""
    settings = load_database_settings(settings_path)
    if into == settings.database:
        raise _fail("restauration par-dessus la base en service refusée")
    admin = _admin_engine(settings, store, directory, database="postgres").execution_options(
        isolation_level="AUTOCOMMIT"
    )
    try:
        restore(DockerTools(settings.container_name, settings.admin_role), manifest, admin=admin, into=into)
    except BackupError as exc:
        raise _fail(str(exc)) from exc
    finally:
        admin.engine.dispose()
    typer.echo(f"Restauré dans {into}. Vérifier : traderia db verify --database {into} --sink <dépôt extérieur>")


@db_app.command("verify")
def verify_command(  # noqa: PLR0917 - options de la ligne de commande
    database: Annotated[str | None, typer.Option("--database")] = None,
    manifest: Annotated[Path | None, typer.Option("--manifest")] = None,
    sink: SinkOption = None,
    offsite_sink: OffsiteOption = None,
    keys_dir: Annotated[Path, typer.Option("--keys")] = CHECKPOINT_KEYS,
    store: StoreOption = "auto",
    directory: DirOption = Path("vault"),
    settings_path: SettingsOption = Path("config/storage/database.yaml"),
) -> None:
    """Vérification complète en lecture seule, fraîcheur comprise (``config/storage/checkpoints.yaml``) : code de
    sortie 2 au moindre problème (échec fermé). Sans dépôt indépendant récent, le résultat n'est jamais « vérifié »."""
    settings = load_database_settings(settings_path)
    policy = load_freshness()
    _distinct_keys(keys_dir, SIGNER_KEYS)
    engine = _admin_engine(settings, store, directory, database=database)
    heads = read_manifest(manifest)["heads"] if manifest is not None else None
    keys = load_checkpoint_public_keys(keys_dir) if keys_dir.exists() else {}
    try:
        report = verify_database(
            engine,
            sinks=_sinks(sink, offsite_sink),
            public_keys=keys,
            expected_heads=heads,
            now=CheckedClock(SystemClock()).now(),
            freshness=policy,
        )
    finally:
        engine.dispose()
    typer.echo(
        f"Contrats : {report.contracts_checked} ; chaînes : {report.streams_checked} ; registres comptables : "
        f"{report.ledgers_checked} ; points de contrôle vérifiés : {report.checkpoints_verified}"
    )
    for problem in report.problems:
        typer.echo(f"PROBLÈME : {problem}", err=True)
    if not report.ok:
        typer.echo("Nouvelles prises de risque interdites tant que ces problèmes ne sont pas résolus.", err=True)
        raise typer.Exit(2)
    typer.echo("Intégrité et fraîcheur vérifiées.")


def _envelope_check(keys: Mapping[str, Ed25519PublicKey]) -> Callable[[Record], None]:
    """Revérifie chaque enveloppe signée du registre à son instant de réception d'origine (ADR 0033)."""
    models: dict[str, type[ContractModel]] = {"Mandate": Mandate, "GlobalLossBudget": GlobalLossBudget}

    def check(record: Record) -> None:
        envelope = SignedEnvelope.model_validate(record.body["envelope"])
        model = models.get(envelope.doc_type)
        if model is None:
            raise ValueError(f"type de document inattendu dans un registre : {envelope.doc_type}")
        verify_document(envelope, model, keys, now=datetime.fromisoformat(str(record.body["received_at"])))

    return check


@db_app.command("import-chain")
def import_chain(  # noqa: PLR0917 - options de la ligne de commande
    file: Annotated[Path, typer.Option("--file", help="Journal chaîné du jalon 1.1 (*.jsonl).")],
    category_name: Annotated[str, typer.Option("--category", help="mandates, global-budgets, loss-budget ou audit.")],
    key_id: Annotated[str, typer.Option("--key-id", help="Clé ckpt-... du coffre : preuve signée de la migration.")],
    sink: SinkOption = None,
    offsite_sink: OffsiteOption = None,
    keys_dir: Annotated[Path, typer.Option("--keys", help="Clés publiques des signataires.")] = SIGNER_KEYS,
    store: StoreOption = "auto",
    directory: DirOption = Path("vault"),
    settings_path: SettingsOption = Path("config/storage/database.yaml"),
) -> None:
    """Importe un journal fichier à l'identique (mêmes empreintes), l'achève par un enregistrement final de migration,
    inscrit la preuve dans PostgreSQL puis la signe dans les dépôts de points de contrôle. Services arrêtés pendant
    l'import ; relançable sans doublon après une interruption ; jamais refait une fois la preuve inscrite."""
    category = CATEGORIES.get(category_name)
    if category is None:
        raise _fail(f"catégorie inconnue (attendu : {', '.join(CATEGORIES)})")
    if not sink and not offsite_sink:
        raise _fail("au moins un dépôt de points de contrôle : la preuve de migration doit être signée et conservée")
    _distinct_keys(CHECKPOINT_KEYS, SIGNER_KEYS)
    secrets = _store(store, directory)
    if not secrets.exists(f"ckpt.{key_id}"):
        raise _fail(f"clé {key_id} absente du coffre : rien n'est importé")
    value = secrets.get(f"ckpt.{key_id}").reveal()
    key = private_key_from_secret(value if isinstance(value, str) else value.decode("ascii"))
    sinks = _sinks(sink, offsite_sink)
    settings = load_database_settings(settings_path)
    check = _envelope_check(load_public_keys(keys_dir)) if category.table == "document_registry" else None
    engine = _admin_engine(settings, store, directory)
    now = CheckedClock(SystemClock()).now()
    try:
        result = import_chained_log(
            file, PgChainedStream(engine, category.table, category.stream), admin=engine, taken_at=now, check=check
        )
        published = publish_checkpoints(engine, sinks, key=key, key_id=key_id, taken_at=now)
    except (
        ChainBusyError,
        ChainIntegrityError,
        CheckpointError,
        DocumentRefusedError,
        SignatureError,
        ValueError,
    ) as exc:
        raise _fail(f"import refusé : {exc}") from exc
    finally:
        engine.dispose()
    head = "vide" if result.head is None else f"seq {result.head.seq}, {result.head.hash[:16]}…"
    typer.echo(f"{result.imported} importé(s), {result.already_present} déjà présent(s) ; tête : {head}")
    typer.echo(
        f"Preuve de migration : {result.proof.checkpoint_stream}, seq {result.proof.tombstone.seq} ; "
        f"{published} point(s) de contrôle signé(s) déposé(s)"
    )
