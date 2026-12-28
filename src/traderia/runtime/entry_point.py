"""Point d'entrée ``traderia-runtime`` : le service de contrôle **simulé**, sur DEV-SIM seulement (ADR 0044, § 3).

Trois commandes : ``start``, ``stop`` et ``constate``. Chacune exige ``--session``, un fichier de
``config/ops/sessions``, et n'a aucune autre option : ni la base, ni le courtier, ni le type de compte ne se choisit.
La base est vérifiée sous ses deux rôles avant toute lecture ; le courtier est factice par construction.

Toutes les commandes se lancent depuis la racine de la même copie du dépôt : la demande d'arrêt et l'arrêt d'urgence
vivent dans ``state/simulation``.

Codes de sortie : 0 fait ; 1 refus, rien n'a commencé ni changé ; 2 fin non constatée, ou erreur **après** un début ou
une demande d'arrêt. Le message d'un code 2 dit ce qui est fait et ce qui reste à faire ; il n'est jamais un refus.
Un seul doute sort en code 1 : la base se perd pendant l'écriture même de « session commencée ». Rien ne tourne alors,
mais l'événement est peut-être écrit ; le message demande de relancer la commande, qui dira si une fin est à constater.
Aucun message ne donne l'adresse de la base, même quand une autre erreur enveloppe celle du pilote.

``start`` n'attend jamais son écran : tout ce qu'elle dit va d'abord dans ``SESSION_JOURNALS``, puis à l'écran par un
fil à part (``traderia.observability.console``). Avant que la session soit connue, il n'y a pas encore de fichier.
"""

from __future__ import annotations

import sys
import time
import traceback
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Annotated, Final

import typer
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from traderia.config.loading import ConfigError, load_public_keys, read_yaml
from traderia.config.simulation_control import load_simulation_control
from traderia.config.simulation_loop import load_simulation_loop
from traderia.config.simulation_market import SimulationMarket
from traderia.config.simulation_service import declared_sessions, load_declared_session, load_simulation_service
from traderia.config.strategy_sim import load_strategy_sim_config
from traderia.control.simulation import SimulationScopeError
from traderia.control_service.simulated_run import Phase, SessionState
from traderia.control_service.simulated_session import EndKind, SessionJournalError
from traderia.control_service.simulated_start import SessionBusyError, SessionNotNamedError, StartRefusedError
from traderia.core.contracts.compliance import RateLimitPolicy
from traderia.core.ports import TIMEFRAME_SECONDS, Clock, SystemClock
from traderia.mt5.guardian_bridge import GuardianFileError
from traderia.mt5.simulation_gate import GUARDIAN_NOT_ASKED
from traderia.mt5.simulation_stop import SIMULATION_STATE
from traderia.observability.console import (
    SESSION_JOURNALS,
    JournalUnavailableError,
    active_console,
    unblocked_console,
)
from traderia.observability.logging import configure_logging, get_logger
from traderia.storage.dataset_bars import DatasetBars, DatasetBarsError
from traderia.storage.db.budget import LeaseError
from traderia.storage.db.command_journal import CommandJournalError, CommandJournalIntegrityError
from traderia.storage.db.settings import DatabaseSettings
from traderia.storage.db.simulation import (
    SimulationDatabaseRefusedError,
    cap_idle_transactions,
    connect_with_limits,
    open_simulation_engine,
)
from traderia.storage.shifted_bars import ShiftedBars
from traderia.storage.simulated_quotes import QuoteSourceError, SimulatedQuotes

from .journal_guard import GuardedIntents
from .simulated_facts import SimulatedFactsRefusedError
from .simulated_service import RunningSession, SimulatedService, SimulatedSettings, SimulatedWorld
from .simulated_stores import CONTROL_ROLE, EXECUTION_ROLE, pg_stores

_log = get_logger(__name__)

SERVICE: Final = "traderia-runtime"
COMPLIANCE: Final = Path("config/compliance.yaml")
CYCLES: Final = Path("config/control/cycle_calendar.yaml")
KEYS: Final = Path("config/keys")
CALENDAR: Final = SIMULATION_STATE / "calendar.yaml"
"""Déclaration du calendrier, écrite à la main pour la session (runbook ``faits-simules.md``)."""

_ENDS: Final = {
    EndKind.ORDINARY: "session finie",
    EndKind.ON_LIMIT: "session finie sur une limite ; la suivante exige un nouveau mandat signé",
    EndKind.NOT_CONSTATED: "fin non constatée ; la session suivante exige un nouveau mandat signé",
}


class StopNotConfirmedError(RuntimeError):
    """La personne n'a pas confirmé l'arrêt demandé : rien n'est écrit."""


_REFUSALS: Final = (
    CommandJournalIntegrityError,  # journal lu, mais abîmé : la base répond, la relancer ne servirait à rien
    ConfigError,
    DatasetBarsError,
    GuardianFileError,
    JournalUnavailableError,
    LeaseError,
    QuoteSourceError,
    SessionBusyError,
    SessionJournalError,
    SessionNotNamedError,
    SimulatedFactsRefusedError,
    SimulationDatabaseRefusedError,
    SimulationScopeError,
    StartRefusedError,
    StopNotConfirmedError,
)

runtime_app = typer.Typer(
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
    help="Service de contrôle SIMULÉ : une session, sur DEV-SIM, avec un courtier factice.",
)
SessionOption = Annotated[
    Path, typer.Option("--session", help="Fichier de la session, par exemple config/ops/sessions/sim-s01.yaml.")
]


def normal_stop(session: Path) -> str:
    return (
        f"Arrêt normal : « {SERVICE} stop --session {session.as_posix()} » dans une seconde fenêtre. "
        "Jamais Ctrl+C, ni la fermeture de la console : ce serait une coupure, donc une fin non constatée."
    )


def state_folder(settings: SimulatedSettings) -> str:
    """En entier : lancée depuis une autre copie du dépôt, une commande viserait d'autres fichiers."""
    return f"Dossier de l'arrêt d'urgence et des demandes d'arrêt : {settings.directory.resolve()}"


def _connect(settings: DatabaseSettings, role: str) -> Engine:
    """La limite d'inactivité se pose ici, avant la première connexion : celle que la garde ouvre reste en service."""
    engine = connect_with_limits(settings, role)
    return cap_idle_transactions(engine, role) if role == EXECUTION_ROLE else engine


def _engine(settings: DatabaseSettings, role: str) -> Engine:
    return open_simulation_engine(settings, role, connect=_connect)


def open_world(market: SimulationMarket, clock: Clock) -> SimulatedWorld:
    """Même jeu, même empreinte et même décalage que le producteur ; cotations tirées de la plus petite unité."""
    dataset = DatasetBars(market.directories, clock, content=market.content)
    smallest = min(market.datasets, key=TIMEFRAME_SECONDS.__getitem__)
    return SimulatedWorld(
        clock=clock,
        monotonic=time.monotonic,
        quotes=SimulatedQuotes(dataset, market.shift_weeks, timeframe=smallest, points=market.points),
        bars=ShiftedBars(dataset, market.shift_weeks),
    )


def load_settings() -> tuple[SimulatedSettings, DatabaseSettings]:
    """Base et marché : ceux du producteur, dans ``strategy-sim.yaml`` et ``simulation-market.yaml``."""
    shared = load_strategy_sim_config()
    settings = SimulatedSettings(
        service=load_simulation_service(),
        loop=load_simulation_loop(),
        control=load_simulation_control(),
        market=shared.market,
        policy=RateLimitPolicy.model_validate(read_yaml(COMPLIANCE)["compliance"]),
        cycles_path=CYCLES,
        calendar_path=CALENDAR,
        directory=SIMULATION_STATE,
        sessions=declared_sessions(),
        public_keys=load_public_keys(KEYS),
    )
    return settings, shared.database


@contextmanager
def opened_service(
    clock: Clock,
    *,
    open_engine: Callable[[DatabaseSettings, str], Engine] = _engine,
    open_market: Callable[[SimulationMarket, Clock], SimulatedWorld] = open_world,
) -> Iterator[tuple[SimulatedService, SimulatedSettings]]:
    settings, database = load_settings()
    control = open_engine(database, CONTROL_ROLE)
    try:
        execution = open_engine(database, EXECUTION_ROLE)
        try:
            stores = pg_stores(control, execution, database, clock)
            console = active_console()
            if console is not None:  # journal non écrit ou disque presque plein : aucune entrée, sorties libres
                stores = replace(stores, intents=GuardedIntents(stores.intents, console.entries_held))
            yield SimulatedService(settings, stores, clock, partial(open_market, settings.market)), settings
        finally:
            execution.dispose()
    finally:
        control.dispose()


@dataclass(slots=True)
class _Progress:
    done: str | None = None
    """Ce qui est déjà fait, et ce qui reste à faire. ``None`` : rien encore, une erreur est donc un refus."""


def _base_failed(error: BaseException) -> bool:
    """La base est en cause, même sous une erreur qui enveloppe celle du pilote : son texte peut citer l'adresse."""
    found: BaseException | None = error
    while found is not None:
        if isinstance(found, SQLAlchemyError | CommandJournalError):
            return True
        found = found.__cause__ or found.__context__
    return False


def _named(error: BaseException) -> str:
    """Le message d'une erreur attendue ; sinon son type et l'endroit, car son message peut citer la base."""
    if isinstance(error, KeyboardInterrupt):
        return "arrêt par Ctrl+C"
    if isinstance(error, _REFUSALS):
        return str(error)
    if _base_failed(error):
        return f"base de simulation indisponible ({type(error).__name__})"
    if isinstance(error, OSError):
        return f"fichier illisible ou non écrit ({type(error).__name__})"
    frames = [f"{Path(frame.filename).name}:{frame.lineno}" for frame in traceback.extract_tb(error.__traceback__)]
    _log.critical("runtime.unexpected_error", error_type=type(error).__name__, frames=frames)
    return f"{type(error).__name__}, imprévue, à {frames[-1]}"


@contextmanager
def _told(unsure: str) -> Iterator[_Progress]:
    """Dit une erreur en une ligne. Avant tout début, c'est un refus (1) ; après, ``done`` dit ce qui est fait (2).
    ``unsure`` complète un refus dû à une panne. Une erreur imprévue avant tout début remonte telle quelle."""
    progress = _Progress()
    try:
        yield progress
    except (Exception, KeyboardInterrupt) as error:
        if progress.done is not None:
            typer.echo(f"Erreur : {_named(error)}.\n{progress.done}", err=True)
            raise typer.Exit(2) from error
        if isinstance(error, _REFUSALS):
            typer.echo(f"Refus : {error}", err=True)
        elif isinstance(error, OSError) or _base_failed(error):
            typer.echo(f"Refus : {_named(error)}. {unsure}", err=True)
        else:
            raise
        raise typer.Exit(1) from error


@contextmanager
def _given_back(running: RunningSession) -> Iterator[None]:
    """Rend le bail et le verrou. La première erreur prime ; celle de la fermeture se journalise."""
    try:
        yield
    except BaseException:
        try:
            running.close()
        except Exception as error:
            _log.error("runtime.not_given_back", error_type=type(error).__name__)
        raise
    running.close()


def _cut(account_ref: str, session: Path) -> str:
    return (
        f"Session {account_ref} coupée. Constatez sa fin : « {SERVICE} constate --session {session.as_posix()} ». "
        "Signez ensuite un nouveau mandat pour la session suivante."
    )


def report(account_ref: str, state: SessionState) -> bool:
    """Dit la fin d'une session. ``False`` : fin non constatée."""
    end = state.end
    if state.phase is Phase.LOCK_LOST or end is None:
        typer.echo(f"Session {account_ref} : verrou perdu, rien n'a été écrit. Fin à constater.", err=True)
        return False
    left = f"positions {end.open_positions}, ordres {end.resting_orders}, issues inconnues {end.unsettled_commands}"
    typer.echo(f"Session {account_ref} : {_ENDS[end.kind]}. Reste : {left}.")
    touched = "inconnues" if end.limits_touched is None else ", ".join(end.limits_touched) or "aucune"
    none_left = "non établies" if end.kind is EndKind.NOT_CONSTATED else "aucune"
    typer.echo(f"Limites touchées pendant la session : {touched}.")
    typer.echo(f"Limites encore actives à la fin : {', '.join(end.limits) or none_left}.")
    return end.kind is not EndKind.NOT_CONSTATED


@runtime_app.command("start")
def start(session: SessionOption) -> None:
    """Démarre la session et la suit jusqu'à sa fin. Exige un mandat signé pour elle et un marché simulé ouvert."""
    console = active_console()
    configure_logging(service=SERVICE, scrubber=None if console is None else console.scrubber)
    with _told("Relancez la commande : elle dira si une session avait commencé.") as progress:
        account_ref = load_declared_session(session).account_ref
        if console is not None:
            console.keep_in(
                SESSION_JOURNALS / f"{account_ref}-service.log",
                title=f"{SERVICE}, session {account_ref}",
                at=SystemClock().now(),
            )
        with opened_service(SystemClock()) as (service, settings):
            running = service.start(account_ref)
            progress.done = _cut(account_ref, session)
            with _given_back(running):
                typer.echo(normal_stop(session))
                typer.echo(state_folder(settings))
                typer.echo(f"Session {account_ref} commencée. {GUARDIAN_NOT_ASKED}.")
                state = running.run(partial(time.sleep, settings.loop.pass_delay_seconds))
                constated = report(account_ref, state)
                if state.end is not None:
                    progress.done = f"La fin de {account_ref} est déjà écrite ; seule la fermeture du service a échoué."
    if not constated:
        raise typer.Exit(2)


def _confirm_stop(account_ref: str) -> None:
    """Un arrêt ne se reprend pas : la personne tape le nom de la session. Une autre réponse, ou aucune, refuse."""
    typer.echo(f"L'arrêt de {account_ref} est définitif : ses positions se ferment et elle ne reprend pas.")
    try:
        answer = str(typer.prompt(f"Pour confirmer, tapez {account_ref}", default="", show_default=False))
    except typer.Abort:
        answer = ""
    if answer.strip() != account_ref:
        raise StopNotConfirmedError("arrêt non confirmé : aucune demande n'est écrite")


@runtime_app.command("stop")
def stop(session: SessionOption) -> None:
    """Demande l'arrêt de la session en cours, après confirmation : ses positions se ferment, puis elle finit. Refuse
    toute autre."""
    configure_logging(service=SERVICE)
    with _told("Aucun arrêt n'est enregistré.") as progress:
        account_ref = load_declared_session(session).account_ref
        _confirm_stop(account_ref)
        with opened_service(SystemClock()) as (service, settings):
            service.request_stop(account_ref)
            folder, wait = state_folder(settings), settings.service.stop_wait_seconds
            asked = (
                f"Arrêt demandé pour {account_ref} : la demande est enregistrée. La fin s'affiche dans la première "
                f"fenêtre, sous {wait} secondes."
            )
            progress.done = asked
    typer.echo(f"{asked}\n{folder}")


@runtime_app.command("constate")
def constate(session: SessionOption) -> None:
    """Écrit la fin non constatée d'une session coupée. Un mandat signé après cet instant est ensuite nécessaire."""
    configure_logging(service=SERVICE)
    with _told("Relancez la commande : elle dira s'il reste une fin à écrire.") as progress:
        account_ref = load_declared_session(session).account_ref
        with opened_service(SystemClock()) as (service, _):
            names = ", ".join(service.constate(account_ref))
            written = f"Fin non constatée écrite pour {names}. La session suivante exige un nouveau mandat signé."
            progress.done = written
    typer.echo(written)


def main() -> None:
    """``stop`` et ``constate`` parlent à une personne et rien ne tourne derrière elles : elles gardent leur écran."""
    if sys.argv[1:2] != ["start"]:
        runtime_app()
        return
    with unblocked_console(told=_REFUSALS):
        runtime_app()


__all__ = ["load_settings", "main", "normal_stop", "open_world", "opened_service", "report", "runtime_app"]
