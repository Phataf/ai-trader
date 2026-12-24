"""``traderia api serve`` : lance l'API de lecture locale de l'interface (jalon 4.2).

Seule sous-commande de ``cli/`` propre au chantier 4 (accord de la coordination du 2026-12-07). Garde-fous, chacun
couvert par un test de refus :

- écoute sur la boucle locale seulement (``127.0.0.1`` par défaut, ou ``::1``) ; aucune option n'ouvre le réseau ;
- connexion sous ``tia_ui`` seulement, vérifiée par ``current_user`` avant d'écouter ;
- droits effectifs de ``tia_ui`` égaux à la liste exacte des objets lus, vérifiés par une seule lecture du catalogue
  (``traderia.api.startup_rights``) : le moindre écart, ou un schéma antérieur à la 0012, refuse le démarrage ;
- aucun chemin vers le mode réel : provenance ``XM_DEMO`` (base ``OPERATIONAL``) ou ``SIMULATED`` (``--simulation``),
  contrôlée par ``check_startup`` ; aucune route d'écriture (``traderia.api.app``) ;
- aucun secret en argument : le mot de passe de ``tia_ui`` est lu dans le coffre (``db.tia-ui``), enregistré dans le
  filtre des journaux et jamais affiché.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

import typer
import uvicorn
from fastapi import FastAPI
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from traderia.api.accounts import DEFAULT_ACCOUNTS_PATH, DeclaredAccounts, load_declared_accounts
from traderia.api.app import create_app
from traderia.api.freshness import DEFAULT_FRESHNESS_PATH, load_snapshot_stale_seconds
from traderia.api.observation_report import DEFAULT_OBSERVATION_SETTINGS_PATH
from traderia.api.observation_series import load_observation_config, observation_reader
from traderia.api.ops import DEFAULT_HEARTBEAT_PATH, OpsHealth, load_heartbeat_settings
from traderia.api.read import PgReadRepository
from traderia.api.schemas import Availability
from traderia.api.serve import (
    DEFAULT_HOST,
    DEFAULT_PORT,
    ApiServeRefusedError,
    ServePlan,
    check_secret_strength,
    plan_serve,
)
from traderia.api.simulation_chain import PgSimulationReads
from traderia.api.simulation_serve import (
    DEFAULT_SIMULATION_API_PATH,
    load_simulation_api_settings,
    open_simulation_api_engine,
    plan_simulation_serve,
)
from traderia.api.simulations import DEFAULT_SIMULATIONS_PATH, SimulationsReader, load_simulations_policy
from traderia.api.startup_rights import rights_deviations, rights_refusal
from traderia.api.views import Assembler, Freshness
from traderia.config.loading import ConfigError
from traderia.core.ports import CheckedClock, SystemClock
from traderia.observability.logging import configure_logging
from traderia.storage.db.environment import EnvironmentStartupRefusedError, check_startup
from traderia.storage.db.settings import (
    DEFAULT_SETTINGS_PATH,
    DatabaseSecretMissingError,
    load_database_settings,
    make_engine,
    role_password,
)
from traderia.storage.db.simulation import SimulationDatabaseRefusedError
from traderia.vault import open_secret_store

api_app = typer.Typer(no_args_is_help=True, help="API de lecture locale de l'interface (jalon 4.2).")


def _fail(message: str) -> typer.Exit:
    typer.echo(f"Refus : {message}", err=True)
    return typer.Exit(1)


def run_server(app: FastAPI, plan: ServePlan) -> None:
    """Écoute (remplaçable dans les tests) : ni en-tête ``Server``, ni journal d'accès, ni en-têtes de mandataire."""
    uvicorn.run(
        app,
        host=plan.host,
        port=plan.port,
        server_header=False,
        date_header=False,
        access_log=False,
        proxy_headers=False,
        log_config=None,
    )


def connect(plan: ServePlan, settings: Path, store: str, directory: Path) -> Engine:
    """Moteur sous ``tia_ui`` ; le mot de passe vient du coffre et rejoint le filtre des journaux."""
    db_settings = load_database_settings(settings)
    secrets = open_secret_store(store, directory)[1]  # type: ignore[arg-type]
    scrubber = configure_logging(service="tia-ui-api")
    password = role_password(secrets, plan.role)
    if password is None:
        raise ApiServeRefusedError(f"aucun coffre : le secret de {plan.role} est obligatoire")
    check_secret_strength(password)  # généré, long et varié ; sinon aucun démarrage
    scrubber.register(password)  # défense en plus : la valeur n'entre déjà dans aucun message
    return make_engine(db_settings, plan.role, secrets)


def check_role(engine: Engine, expected: str) -> None:
    """Rôle de la connexion, puis ses droits effectifs : la liste exacte des objets lus, rien de plus, rien de moins."""
    with engine.connect() as connection:
        user = connection.execute(text("SELECT current_user")).scalar_one()
        if user != expected:
            raise ApiServeRefusedError(f"connexion sous {user!r} au lieu de {expected!r}")
        deviations = rights_deviations(connection, expected)
    if deviations:
        raise ApiServeRefusedError(rights_refusal(deviations, expected))


@api_app.command("serve")
def serve(  # noqa: PLR0917 - options de la ligne de commande
    host: Annotated[str, typer.Option(help="Adresse d'écoute : 127.0.0.1 ou ::1 seulement.")] = DEFAULT_HOST,
    port: Annotated[int, typer.Option(help="Port d'écoute.")] = DEFAULT_PORT,
    simulation: Annotated[
        bool, typer.Option("--simulation", help="Lire une base SIMULATION (provenance SIMULATED).")
    ] = False,
    settings: Annotated[
        Path, typer.Option("--settings", help="Paramètres de base sans secret.")
    ] = DEFAULT_SETTINGS_PATH,
    accounts: Annotated[
        Path, typer.Option("--accounts", help="Comptes de démo déclarés (local) ; seuls référence et type sont lus.")
    ] = DEFAULT_ACCOUNTS_PATH,
    freshness: Annotated[
        Path, typer.Option("--freshness", help="Seuil de fraîcheur de la photographie du compte (H-UI-SNAPSHOT-STALE).")
    ] = DEFAULT_FRESHNESS_PATH,
    simulations: Annotated[
        Path, typer.Option("--simulations", help="Répertoire et limites des séances simulées affichées (sans secret).")
    ] = DEFAULT_SIMULATIONS_PATH,
    observation: Annotated[
        Path,
        typer.Option(
            "--observation",
            help="Réglage local de l'observation D11 : un rapport ou un dossier de passages (non versionné).",
        ),
    ] = DEFAULT_OBSERVATION_SETTINGS_PATH,
    store: Annotated[Literal["auto", "keyring", "dpapi-file"], typer.Option("--store")] = "auto",
    directory: Annotated[Path, typer.Option("--dir", help="Répertoire du repli DPAPI.")] = Path("vault"),
) -> None:
    """Lance l'API de lecture sous le rôle tia_ui, en lecture seule."""
    try:
        plan = plan_serve(host=host, port=port, simulation=simulation)
    except ApiServeRefusedError as exc:
        raise _fail(str(exc)) from None
    try:
        snapshot_stale = load_snapshot_stale_seconds(freshness)  # avant toute connexion
        sessions = load_simulations_policy(simulations)
        observed = load_observation_config(observation)
    except ConfigError as exc:
        raise _fail(str(exc)) from None
    try:
        heartbeat = load_heartbeat_settings(DEFAULT_HEARTBEAT_PATH)
        engine = connect(plan, settings, store, directory)
        kind = check_startup(engine, plan.origin)
        check_role(engine, plan.role)
    except (ConfigError, DatabaseSecretMissingError, EnvironmentStartupRefusedError, ApiServeRefusedError) as exc:
        raise _fail(str(exc)) from None
    except SQLAlchemyError as exc:
        raise _fail(f"base injoignable ({type(exc).__name__})") from None  # jamais le texte : il peut citer l'URL
    repo = PgReadRepository(engine)
    clock = CheckedClock(SystemClock())
    app = create_app(
        Assembler(
            repo,
            clock,
            lambda: load_declared_accounts(accounts),
            freshness=Freshness(snapshot_stale_after_seconds=snapshot_stale),
            simulations=SimulationsReader(sessions) if sessions is not None else None,
            observation=observation_reader(observed),
            heartbeat=heartbeat,
        ),
        allowed_hosts=plan.allowed_hosts,
        ops=OpsHealth(repo, clock, heartbeat),
    )
    typer.echo(
        f"API de lecture sur http://{plan.host}:{plan.port}/api/v1 (base {kind.value}, rôle {plan.role}, "
        f"provenance {plan.origin.value}). Arrêt : Ctrl+C."
    )
    run_server(app, plan)


@api_app.command("serve-sim")
def serve_sim(
    host: Annotated[str, typer.Option(help="Adresse d'écoute : 127.0.0.1 ou ::1 seulement.")] = DEFAULT_HOST,
    settings: Annotated[
        Path, typer.Option("--settings", help="Cible DEV-SIM sans secret.")
    ] = DEFAULT_SIMULATION_API_PATH,
) -> None:
    """Lance l'API de lecture de SIMULATION sur 8766, en lecture seule, sur DEV-SIM seulement.

    Ni port ni rôle à choisir, aucun coffre, aucun mot de passe, aucun fichier du propriétaire (comptes, observation).
    """
    try:
        plan = plan_simulation_serve(host=host)
        database = load_simulation_api_settings(settings)
        heartbeat = load_heartbeat_settings(DEFAULT_HEARTBEAT_PATH)
        configure_logging(service="tia-ui-api-sim")
        engine = open_simulation_api_engine(database)
    except (ApiServeRefusedError, ConfigError, SimulationDatabaseRefusedError) as exc:
        raise _fail(str(exc)) from None
    except SQLAlchemyError as exc:
        raise _fail(f"base injoignable ({type(exc).__name__})") from None  # jamais le texte : il peut citer l'URL
    repo = PgReadRepository(engine)
    clock = CheckedClock(SystemClock())
    app = create_app(
        Assembler(
            repo,
            clock,
            lambda: DeclaredAccounts(Availability.NOT_DEPLOYED),
            simulation_reads=PgSimulationReads(engine),
            heartbeat=heartbeat,
        ),
        allowed_hosts=plan.allowed_hosts,
        ops=OpsHealth(repo, clock, heartbeat),
    )
    typer.echo(
        f"API de SIMULATION sur http://{plan.host}:{plan.port}/api/v1 (base {database.database} de type SIMULATION, "
        f"rôle {plan.role}, provenance {plan.origin.value}). Arrêt : Ctrl+C."
    )
    run_server(app, plan)


__all__ = ["api_app", "check_role", "connect", "run_server", "serve", "serve_sim"]
