"""``traderia ops`` : état des services et chien de garde (jalon 1.9), en lecture seule.

- ``status`` : affiche l'état de chaque service suivi, en français, à partir de ``tia.service_states`` lue sous
  ``tia_ui`` (mêmes garde-fous que ``traderia api serve``).
- ``watch`` : chien de garde ; il observe et notifie les transitions, **il ne redémarre rien** (le redémarrage relève
  du gestionnaire de services Windows, chantier 6). Notificateur par défaut : le journal seul. Telegram ne sert que
  sur l'option explicite ``--telegram`` ; son activation réelle demande une autorisation distincte du propriétaire.
- ``watch`` suit aussi l'arrêt d'urgence (tâche 4.11, E6) : niveau et instant de ``tia.kill_switch_states``, jamais
  le motif ; une pause ou un arrêt est notifié avec la mention « origine non lue ». « Aucun arrêt » n'est lu que d'un
  service de contrôle en ordre.
- Aucun secret en argument ni à l'écran ; aucune écriture en base.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Annotated, Literal

import typer
from sqlalchemy.exc import SQLAlchemyError

from traderia.api.ops import DEFAULT_HEARTBEAT_PATH, HeartbeatSettings, OpsHealth, load_heartbeat_settings
from traderia.api.read import PgReadRepository, ReadRepository
from traderia.api.reading import attempt
from traderia.api.serve import DEFAULT_HOST, DEFAULT_PORT, ApiServeRefusedError, plan_serve
from traderia.api.stop_reading import control_beat
from traderia.cli.api import check_role, connect
from traderia.config.loading import ConfigError
from traderia.core.contracts import ClockCheck, OpsHealthReport, ServiceState
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.core.ports import CheckedClock, Clock, SystemClock
from traderia.notify.delivery import LogNotifier, Notifier
from traderia.notify.messages import STATE_LABELS
from traderia.notify.telegram import NotifierConfigurationError, TelegramNotifier, default_client
from traderia.notify.watchdog import KillSwitchReading, ReportSource, Watchdog
from traderia.storage.db.environment import EnvironmentStartupRefusedError, check_startup
from traderia.storage.db.settings import DEFAULT_SETTINGS_PATH, DatabaseSecretMissingError
from traderia.vault import open_secret_store

ops_app = typer.Typer(
    no_args_is_help=True, help="Exploitation : état des services et chien de garde (lecture seule, aucun redémarrage)."
)

Store = Literal["auto", "keyring", "dpapi-file"]
DEFAULT_INTERVAL_SECONDS = 30.0


def _fail(message: str) -> typer.Exit:
    typer.echo(f"Refus : {message}", err=True)
    return typer.Exit(1)


def make_clock() -> Clock:
    return CheckedClock(SystemClock())


def open_repository(*, simulation: bool, settings: Path, store: Store, directory: Path) -> ReadRepository:
    """Dépôt en lecture seule sous ``tia_ui`` (remplaçable dans les tests)."""
    plan = plan_serve(host=DEFAULT_HOST, port=DEFAULT_PORT, simulation=simulation)
    engine = connect(plan, settings, store, directory)
    check_startup(engine, plan.origin)
    check_role(engine, plan.role)
    return PgReadRepository(engine)


def telegram_notifier(*, store: Store, directory: Path, clock: Clock) -> Notifier:
    secrets = open_secret_store(store, directory)[1]
    if secrets is None:
        raise NotifierConfigurationError("aucun coffre : les secrets notify.telegram.* sont obligatoires")
    return TelegramNotifier(secrets, default_client(), clock)


def build_notifier(*, telegram: bool, store: Store, directory: Path, clock: Clock) -> Notifier:
    if telegram:
        return telegram_notifier(store=store, directory=directory, clock=clock)
    return LogNotifier()


def read_kill_switch(repo: ReadRepository, health: ReportSource | None = None) -> KillSwitchReading:
    """Niveau de l'arrêt d'urgence ; une lecture impossible, absente ou une valeur inconnue n'est pas un niveau.

    « Aucun arrêt » n'est un niveau que si ``health`` montre un service de contrôle en ordre (``stop_reading``) ; un
    arrêt actif est rendu dans tous les cas. Le battement se lit avant la ligne.
    Un échec n'est journalisé que par sa classe et son code SQLSTATE (``attempt``), jamais par son texte.
    """
    confirmed = health is not None and control_beat(health()).healthy
    row = attempt("kill_switch", repo.kill_switch).value
    if row is None:
        return KillSwitchReading(level=None, since=None)
    try:
        level = KillSwitchLevel(row.level)
    except ValueError:
        return KillSwitchReading(level=None, since=None)
    if level is KillSwitchLevel.NONE and not confirmed:
        return KillSwitchReading(level=None, since=None)
    return KillSwitchReading(level=level, since=row.since)


def format_report(report: OpsHealthReport) -> list[str]:
    lines = [
        f"État des services au {report.generated_at_utc:%Y-%m-%d %H:%M:%S} UTC "
        f"(dégradé après {report.degraded_after_seconds} s, arrêté après {report.stopped_after_seconds} s)"
    ]
    if report.clock_check is ClockCheck.UNQUALIFIED:
        lines.append("Attention : horloge non qualifiée (D3) ; les états fondés sur un âge ne sont pas certains.")
    for h in report.services:
        if h.state is ServiceState.UNKNOWN or h.last_beat_utc is None:
            lines.append(f"  {h.service} : {STATE_LABELS[ServiceState.UNKNOWN]} (aucun battement)")
        else:
            lines.append(f"  {h.service} : {STATE_LABELS[h.state]} (dernier battement {h.last_beat_utc:%H:%M:%S} UTC)")
    return lines


def _health(
    *, simulation: bool, settings: Path, store: Store, directory: Path, heartbeat: Path
) -> tuple[OpsHealth, Clock, ReadRepository]:
    try:
        thresholds: HeartbeatSettings = load_heartbeat_settings(heartbeat)
        repo = open_repository(simulation=simulation, settings=settings, store=store, directory=directory)
    except (ConfigError, DatabaseSecretMissingError, EnvironmentStartupRefusedError, ApiServeRefusedError) as exc:
        raise _fail(str(exc)) from None
    except SQLAlchemyError as exc:
        raise _fail(f"base injoignable ({type(exc).__name__})") from None  # jamais le texte : il peut citer l'URL
    clock = make_clock()
    return OpsHealth(repo, clock, thresholds), clock, repo


SimulationOption = Annotated[bool, typer.Option("--simulation", help="Lire une base SIMULATION.")]
SettingsOption = Annotated[Path, typer.Option("--settings", help="Paramètres de base sans secret.")]
StoreOption = Annotated[Store, typer.Option("--store")]
DirOption = Annotated[Path, typer.Option("--dir", help="Répertoire du repli DPAPI.")]
HeartbeatOption = Annotated[Path, typer.Option("--heartbeat", help="Seuils de l'état des services.")]


@ops_app.command("status")
def status(
    simulation: SimulationOption = False,
    settings: SettingsOption = DEFAULT_SETTINGS_PATH,
    store: StoreOption = "auto",
    directory: DirOption = Path("vault"),
    heartbeat: HeartbeatOption = DEFAULT_HEARTBEAT_PATH,
) -> None:
    """Affiche l'état de chaque service suivi."""
    ops, _, _ = _health(simulation=simulation, settings=settings, store=store, directory=directory, heartbeat=heartbeat)
    for line in format_report(ops.health()):
        typer.echo(line)


@ops_app.command("watch")
def watch(  # noqa: PLR0917 - options de la ligne de commande
    interval: Annotated[float, typer.Option(help="Secondes entre deux relevés.")] = DEFAULT_INTERVAL_SECONDS,
    ticks: Annotated[int, typer.Option(help="Nombre de relevés, 0 pour continuer jusqu'à Ctrl+C.")] = 0,
    telegram: Annotated[
        bool, typer.Option("--telegram", help="Notifier par Telegram (activation réelle sur autorisation).")
    ] = False,
    simulation: SimulationOption = False,
    settings: SettingsOption = DEFAULT_SETTINGS_PATH,
    store: StoreOption = "auto",
    directory: DirOption = Path("vault"),
    heartbeat: HeartbeatOption = DEFAULT_HEARTBEAT_PATH,
) -> None:
    """Chien de garde : observe et notifie les transitions d'état ; ne redémarre rien."""
    if ticks < 0:
        raise _fail("nombre de relevés négatif")
    ops, clock, repo = _health(
        simulation=simulation, settings=settings, store=store, directory=directory, heartbeat=heartbeat
    )
    try:
        notifier = build_notifier(telegram=telegram, store=store, directory=directory, clock=clock)
    except NotifierConfigurationError as exc:
        raise _fail(str(exc)) from None
    dog = Watchdog(ops.health, notifier, clock, kill_switch=lambda: read_kill_switch(repo, ops.health))
    typer.echo(
        f"Chien de garde {dog.instance_id} : il observe et notifie, il ne redémarre rien "
        f"({'Telegram' if telegram else 'journal seul'}, relevé toutes les {interval:g} s). Arrêt : Ctrl+C."
    )
    stop = threading.Event()
    try:
        done = dog.run(interval_seconds=interval, wait=stop.wait, max_ticks=ticks or None)
    except ValueError as exc:
        raise _fail(str(exc)) from None
    except KeyboardInterrupt:
        stop.set()
        typer.echo("Chien de garde arrêté.")
        typer.echo(_delivery_summary(dog))
        return
    typer.echo(f"Chien de garde arrêté après {done} relevé(s).")
    typer.echo(_delivery_summary(dog))


def _delivery_summary(dog: Watchdog) -> str:
    """Envois encore en attente et envois abandonnés : un échec d'envoi n'est jamais silencieux."""
    return f"Envois en attente : {dog.pending} ; abandonnés : {dog.abandoned_total}."


__all__ = [
    "build_notifier",
    "format_report",
    "make_clock",
    "open_repository",
    "ops_app",
    "read_kill_switch",
    "telegram_notifier",
]
