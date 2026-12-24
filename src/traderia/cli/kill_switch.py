"""CLI ``traderia kill-switch`` : arrêt d'urgence du poste (jalon 1.8.2 ; AC1-19 ; `docs/runbook/arret-urgence.md`).

Arrêter ne demande ni confirmation ni secret. Réarmer ne lit qu'une enveloppe signée : le brouillon préparé ici se
signe ailleurs, sur le poste du propriétaire (``traderia doc sign``). Aucune commande ne demande de clé ni de phrase de
passe, ni n'affiche de numéro de compte.

Deux arrêts d'urgence existent, chacun avec son journal et ses verrous : celui du poste, pour les comptes de démo XM, et
celui de la simulation (``--simulation``), pour les sessions déclarées dans ``config/ops/sessions``. Une commande n'agit
que sur un seul, et chaque ligne écrite dit lequel.

Codes de sortie : 0 tout est en place ; 1 refus, rien n'a changé ; 2 arrêt posé mais incomplet, ou état indisponible.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Final

import typer
import yaml
from pydantic import ValidationError

from traderia.config import ConfigError, DocumentRefusedError, load_envelope, load_public_keys
from traderia.config.simulation_service import declared_sessions
from traderia.control.kill_switch import JOURNAL_ERRORS, KillSwitch, RearmRefusedError, initialise_journal
from traderia.core.contracts import KillSwitchCommand, RearmDocument
from traderia.core.contracts.enums import KillSwitchLevel, KillSwitchOrigin
from traderia.core.ids import uuid7
from traderia.core.ports import Clock, ClockRegressionError, SystemClock
from traderia.core.signing import SignatureError
from traderia.mt5.accounts import load_demo_accounts
from traderia.mt5.guardian_bridge import COMMON_FILES_HYPOTHESIS, GuardianFileError, GuardianFiles
from traderia.mt5.guardian_locks import GuardianLocks
from traderia.mt5.simulation_stop import SIMULATION_STATE, simulation_journal, simulation_kill_switch

INCOMPLETE: Final = 2

kill_switch_app = typer.Typer(no_args_is_help=True, help="Arrêt d'urgence : arrêter, voir l'état, réarmer.")

SimulationOption = Annotated[
    bool,
    typer.Option("--simulation", help="Arrêt d'urgence de la simulation ; sans --journal, --common ni --accounts."),
]
JournalOption = Annotated[
    Path | None,
    typer.Option("--journal", help="Journal local de l'arrêt d'urgence.", show_default="state/kill_switch.jsonl"),
]
CommonOption = Annotated[
    Path | None,
    typer.Option(
        "--common",
        help=f"Dossier commun des terminaux ({COMMON_FILES_HYPOTHESIS}, à relever en démo). Obligatoire pour ce poste.",
    ),
]
AccountsOption = Annotated[
    Path | None,
    typer.Option(
        "--accounts", help="Comptes de démo (local, ignoré par git).", show_default="config/demo/accounts.yaml"
    ),
]
KeysOption = Annotated[Path, typer.Option("--keys", help="Répertoire des clés publiques.")]

DEFAULT_JOURNAL: Final = Path("state/kill_switch.jsonl")
DEFAULT_ACCOUNTS: Final = Path("config/demo/accounts.yaml")
DEFAULT_KEYS: Final = Path("config/keys")
HOLDS_ONLY: Final = (
    "Limite : cet arrêt retient les entrées et ne ferme aucune position. Pour fermer, demandez l'arrêt de la session."
)


class StopLevel(StrEnum):
    PAUSE = "pause"
    CLOSE_ALL = "close-all"


COMPUTER: Final = "ce poste, comptes de démo XM"
SIMULATION: Final = "SIMULATION"

LEVELS: Final = {
    StopLevel.PAUSE: KillSwitchLevel.PAUSE_ENTRIES,
    StopLevel.CLOSE_ALL: KillSwitchLevel.CLOSE_ALL_AND_LOCK,
}


def _clock() -> Clock:
    return SystemClock()


@dataclass(frozen=True, slots=True)
class _Target:
    """Arrêt d'urgence visé. Toute ligne écrite par une commande passe par lui, et porte donc son nom."""

    simulated: bool
    journal: Path
    common: Path | None = None
    accounts: Path = DEFAULT_ACCOUNTS

    def say(self, message: str, *, err: bool = False) -> None:
        typer.echo(f"[{SIMULATION if self.simulated else COMPUTER}] {message}", err=err)

    def refused(self, message: str) -> typer.Exit:
        self.say(f"Refus : {message}", err=True)
        return typer.Exit(1)

    def report(self, failures: tuple[str, ...]) -> None:
        for failure in failures:
            self.say(f"Incomplet : {failure}", err=True)
        if failures:
            raise typer.Exit(INCOMPLETE)

    def open(self, keys: Path | None = None) -> tuple[KillSwitch, tuple[str, ...]]:
        """Arrêt d'urgence et comptes. Les clés publiques ne servent qu'à lever un verrou : leur absence n'empêche pas
        d'arrêter."""
        try:
            public = load_public_keys(keys) if keys is not None else {}
            if self.simulated:
                sessions = declared_sessions()
                return simulation_kill_switch(self.journal.parent, sessions, public, _clock()), sessions
            if self.common is None:
                raise typer.BadParameter("obligatoire sans --simulation", param_hint="--common")
            configured = load_demo_accounts(self.accounts)
            files = {ref: GuardianFiles(self.common, cfg.login) for ref, cfg in configured.items() if cfg.is_filled}
        except (ConfigError, GuardianFileError) as exc:
            raise self.refused(str(exc)) from exc
        except ValidationError as exc:
            raise self.refused("fichier des comptes non conforme") from exc
        if not files:
            raise self.refused("aucun compte renseigné dans le fichier des comptes : aucun verrou à poser")
        return KillSwitch(self.journal, GuardianLocks(files, public), _clock()), tuple(sorted(files))


def _target(
    simulation: bool, *, journal: Path | None, common: Path | None = None, accounts: Path | None = None
) -> _Target:
    if not simulation:
        return _Target(False, journal or DEFAULT_JOURNAL, common, accounts or DEFAULT_ACCOUNTS)
    target = _Target(True, simulation_journal(SIMULATION_STATE))
    given = {"--journal": journal, "--common": common, "--accounts": accounts}
    wrong = [name for name, value in given.items() if value is not None]
    if wrong:
        raise target.refused(f"--simulation ne se combine pas avec {', '.join(wrong)}")
    # avant tout refus : lancée depuis une autre copie du dépôt, la commande viserait d'autres fichiers
    target.say(f"Dossier : {SIMULATION_STATE.resolve()}")
    return target


@kill_switch_app.command("init")
def init(*, journal: JournalOption = None, simulation: SimulationOption = False) -> None:
    """Premier démarrage du poste. Un journal perdu n'est pas un premier démarrage : lisez d'abord le runbook."""
    target = _target(simulation, journal=journal)
    try:
        initialise_journal(target.journal, _clock())
    except JOURNAL_ERRORS as exc:
        raise target.refused(str(exc)) from exc
    target.say("Journal de l'arrêt d'urgence initialisé. Les verrous présents restent en vigueur.")


@kill_switch_app.command("engage")
def engage(
    *,
    level: Annotated[StopLevel, typer.Option("--level", help="pause : plus d'entrée ; close-all : tout fermer.")],
    common: CommonOption = None,
    reason: Annotated[str, typer.Option("--reason", help="Motif, sans donnée privée.")] = "",
    account: Annotated[list[str] | None, typer.Option("--account", help="Répétable ; absent : tous.")] = None,
    journal: JournalOption = None,
    accounts: AccountsOption = None,
    simulation: SimulationOption = False,
) -> None:
    """Arrête immédiatement, sans confirmation."""
    target = _target(simulation, journal=journal, common=common, accounts=accounts)
    switch, known = target.open()
    unknown = sorted(set(account or ()) - set(known))
    if unknown:
        raise target.refused(f"compte inconnu ou non renseigné : {', '.join(unknown)}")
    try:
        command = KillSwitchCommand(
            command_id=uuid7(),
            issued_at=_clock().now(),
            level=LEVELS[level],
            origin=KillSwitchOrigin.OWNER_CLI,
            reason=reason,
            # la simulation nomme ses sessions : un arrêt sans nom viserait aussi celles qui n'existent pas encore
            account_refs=tuple(account or (known if simulation else ())),
        )
    except ValidationError as exc:
        raise target.refused("motif trop long (500 caractères au plus)") from exc
    failures = switch.engage(command)
    target.say(f"Arrêt {command.level.value} demandé : {command.command_id}")
    if simulation and level is StopLevel.CLOSE_ALL:
        target.say(HOLDS_ONLY)
    target.report(failures)


@kill_switch_app.command("status")
def status(
    *,
    common: CommonOption = None,
    journal: JournalOption = None,
    accounts: AccountsOption = None,
    simulation: SimulationOption = False,
) -> None:
    """Niveau en vigueur et arrêts à lever, par compte. Lecture seule."""
    target = _target(simulation, journal=journal, common=common, accounts=accounts)
    switch, known = target.open()
    complete = True
    for ref in known:
        state = switch.state(ref)
        target.say(f"{ref} : {state.level.value if state else 'INDISPONIBLE (entrées refusées)'}")
        try:
            stops = switch.active_stops(ref)
        except JOURNAL_ERRORS as exc:
            target.say(f"  journal indisponible ({type(exc).__name__})", err=True)
            complete = False
            continue
        complete = complete and state is not None
        for stop in stops:
            target.say(
                f"  {stop.command_id} {stop.level.value} {stop.origin.value} "
                f"{stop.issued_at:%Y-%m-%d %H:%M:%S} UTC {stop.reason}"
            )
    if not complete:
        raise typer.Exit(INCOMPLETE)


@kill_switch_app.command("sync")
def sync(
    *,
    common: CommonOption = None,
    journal: JournalOption = None,
    accounts: AccountsOption = None,
    simulation: SimulationOption = False,
    keys: KeysOption = DEFAULT_KEYS,
) -> None:
    """Remet le journal et les verrous en accord ; ne lève aucun arrêt."""
    target = _target(simulation, journal=journal, common=common, accounts=accounts)
    switch, _ = target.open(keys)
    target.report(switch.sync())
    target.say("Journal et verrous en accord.")


@kill_switch_app.command("draft")
def draft(
    *,
    common: CommonOption = None,
    out_dir: Annotated[Path, typer.Option("--out-dir", help="Dossier des brouillons, un par arrêt.")],
    hours: Annotated[int, typer.Option("--hours", min=1, max=24, help="Validité du document.")] = 24,
    journal: JournalOption = None,
    accounts: AccountsOption = None,
    simulation: SimulationOption = False,
) -> None:
    """Prépare un brouillon de réarmement par arrêt actif. Un brouillon non signé ne lève rien."""
    target = _target(simulation, journal=journal, common=common, accounts=accounts)
    switch, known = target.open()
    stops: dict[KillSwitchCommand, list[str]] = {}
    try:
        for ref in known:
            for stop in switch.active_stops(ref):
                stops.setdefault(stop, []).append(ref)
    except JOURNAL_ERRORS as exc:
        raise target.refused(f"journal indisponible ({type(exc).__name__})") from exc
    now = _clock().now()
    out_dir.mkdir(parents=True, exist_ok=True)
    for stop, refs in stops.items():
        document = RearmDocument(
            document_id=uuid7(),
            issued_at=now,
            valid_until=now + timedelta(hours=hours),
            account_refs=tuple(refs),
            lock_command_id=stop.command_id,
            lock_level=stop.level,
            reason="",
        )
        path = out_dir / f"rearm-{stop.command_id}.yaml"
        if path.exists():
            raise target.refused(f"{path} existe déjà : aucune réécriture")
        path.write_text(
            yaml.safe_dump(document.model_dump(mode="json"), allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
        target.say(f"{path} : lève {stop.level.value} ({stop.origin.value}) pour {', '.join(refs)}")
    target.say(f"{len(stops)} brouillon(s), à relire puis à signer sur le poste du propriétaire.")


@kill_switch_app.command("rearm")
def rearm(
    *,
    source: Annotated[Path, typer.Option("--in", help="Enveloppe signée (JSON).")],
    common: CommonOption = None,
    journal: JournalOption = None,
    accounts: AccountsOption = None,
    simulation: SimulationOption = False,
    keys: KeysOption = DEFAULT_KEYS,
) -> None:
    """Lève l'arrêt visé par une enveloppe signée du propriétaire, une seule fois."""
    target = _target(simulation, journal=journal, common=common, accounts=accounts)
    switch, _ = target.open(keys)
    try:
        failures = switch.rearm(load_envelope(source), load_public_keys(keys))
    except (ConfigError, SignatureError, DocumentRefusedError, RearmRefusedError, ClockRegressionError) as exc:
        raise target.refused(str(exc)) from exc
    except JOURNAL_ERRORS as exc:
        raise target.refused(f"journal indisponible ({type(exc).__name__}) : arrêt toujours en vigueur") from exc
    target.say("Arrêt levé au vu du document signé. Vérifiez l'état : d'autres arrêts peuvent rester actifs.")
    target.report(failures)
