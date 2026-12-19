"""CLI ``traderia kill-switch`` : arrêt d'urgence du poste (jalon 1.8.2 ; AC1-19 ; `docs/runbook/arret-urgence.md`).

Arrêter ne demande ni confirmation ni secret. Réarmer ne lit qu'une enveloppe signée : le brouillon préparé ici se
signe ailleurs, sur le poste du propriétaire (``traderia doc sign``). Aucune commande ne demande de clé ni de phrase de
passe, ni n'affiche de numéro de compte.

Codes de sortie : 0 tout est en place ; 1 refus, rien n'a changé ; 2 arrêt posé mais incomplet, ou état indisponible.
"""

from __future__ import annotations

from datetime import timedelta
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Final

import typer
import yaml
from pydantic import ValidationError

from traderia.config import ConfigError, DocumentRefusedError, load_envelope, load_public_keys
from traderia.control.kill_switch import JOURNAL_ERRORS, KillSwitch, RearmRefusedError, initialise_journal
from traderia.core.contracts import KillSwitchCommand, RearmDocument
from traderia.core.contracts.enums import KillSwitchLevel, KillSwitchOrigin
from traderia.core.ids import uuid7
from traderia.core.ports import Clock, ClockRegressionError, SystemClock
from traderia.core.signing import SignatureError
from traderia.mt5.accounts import load_demo_accounts
from traderia.mt5.guardian_bridge import COMMON_FILES_HYPOTHESIS, GuardianFileError, GuardianFiles
from traderia.mt5.guardian_locks import GuardianLocks

INCOMPLETE: Final = 2

kill_switch_app = typer.Typer(no_args_is_help=True, help="Arrêt d'urgence : arrêter, voir l'état, réarmer.")

JournalOption = Annotated[Path, typer.Option("--journal", help="Journal local de l'arrêt d'urgence.")]
CommonOption = Annotated[
    Path, typer.Option("--common", help=f"Dossier commun des terminaux ({COMMON_FILES_HYPOTHESIS}, à relever en démo).")
]
AccountsOption = Annotated[Path, typer.Option("--accounts", help="Comptes de démo (local, ignoré par git).")]
KeysOption = Annotated[Path, typer.Option("--keys", help="Répertoire des clés publiques.")]

DEFAULT_JOURNAL: Final = Path("state/kill_switch.jsonl")
DEFAULT_ACCOUNTS: Final = Path("config/demo/accounts.yaml")
DEFAULT_KEYS: Final = Path("config/keys")


class StopLevel(StrEnum):
    PAUSE = "pause"
    CLOSE_ALL = "close-all"


LEVELS: Final = {
    StopLevel.PAUSE: KillSwitchLevel.PAUSE_ENTRIES,
    StopLevel.CLOSE_ALL: KillSwitchLevel.CLOSE_ALL_AND_LOCK,
}


def _clock() -> Clock:
    return SystemClock()


def _fail(message: str, code: int = 1) -> typer.Exit:
    typer.echo(f"Refus : {message}", err=True)
    return typer.Exit(code)


def _report(failures: tuple[str, ...]) -> None:
    for failure in failures:
        typer.echo(f"Incomplet : {failure}", err=True)
    if failures:
        raise typer.Exit(INCOMPLETE)


def _open(journal: Path, common: Path, accounts: Path, keys: Path | None = None) -> tuple[KillSwitch, tuple[str, ...]]:
    """Arrêt d'urgence et comptes du poste. Les clés publiques ne servent qu'à lever un verrou : leur absence
    n'empêche pas d'arrêter."""
    try:
        configured = load_demo_accounts(accounts)
        files = {ref: GuardianFiles(common, cfg.login) for ref, cfg in configured.items() if cfg.is_filled}
    except (ConfigError, GuardianFileError) as exc:
        raise _fail(str(exc)) from exc
    except ValidationError as exc:
        raise _fail("fichier des comptes non conforme") from exc
    if not files:
        raise _fail("aucun compte renseigné dans le fichier des comptes : aucun verrou à poser")
    try:
        public = load_public_keys(keys) if keys is not None else {}
    except ConfigError as exc:
        raise _fail(str(exc)) from exc
    return KillSwitch(journal, GuardianLocks(files, public), _clock()), tuple(sorted(files))


@kill_switch_app.command("init")
def init(journal: JournalOption = DEFAULT_JOURNAL) -> None:
    """Premier démarrage du poste. Un journal perdu n'est pas un premier démarrage : lisez d'abord le runbook."""
    try:
        initialise_journal(journal, _clock())
    except JOURNAL_ERRORS as exc:
        raise _fail(str(exc)) from exc
    typer.echo("Journal de l'arrêt d'urgence initialisé. Les verrous présents restent en vigueur.")


@kill_switch_app.command("engage")
def engage(
    *,
    level: Annotated[StopLevel, typer.Option("--level", help="pause : plus d'entrée ; close-all : tout fermer.")],
    common: CommonOption,
    reason: Annotated[str, typer.Option("--reason", help="Motif, sans donnée privée.")] = "",
    account: Annotated[list[str] | None, typer.Option("--account", help="Répétable ; absent : tous.")] = None,
    journal: JournalOption = DEFAULT_JOURNAL,
    accounts: AccountsOption = DEFAULT_ACCOUNTS,
) -> None:
    """Arrête immédiatement, sans confirmation."""
    switch, known = _open(journal, common, accounts)
    unknown = sorted(set(account or ()) - set(known))
    if unknown:
        raise _fail(f"compte inconnu ou non renseigné : {', '.join(unknown)}")
    try:
        command = KillSwitchCommand(
            command_id=uuid7(),
            issued_at=_clock().now(),
            level=LEVELS[level],
            origin=KillSwitchOrigin.OWNER_CLI,
            reason=reason,
            account_refs=tuple(account or ()),
        )
    except ValidationError as exc:
        raise _fail("motif trop long (500 caractères au plus)") from exc
    failures = switch.engage(command)
    typer.echo(f"Arrêt {command.level.value} demandé : {command.command_id}")
    _report(failures)


@kill_switch_app.command("status")
def status(
    common: CommonOption,
    journal: JournalOption = DEFAULT_JOURNAL,
    accounts: AccountsOption = DEFAULT_ACCOUNTS,
) -> None:
    """Niveau en vigueur et arrêts à lever, par compte. Lecture seule."""
    switch, known = _open(journal, common, accounts)
    complete = True
    for ref in known:
        state = switch.state(ref)
        typer.echo(f"{ref} : {state.level.value if state else 'INDISPONIBLE (entrées refusées)'}")
        try:
            stops = switch.active_stops(ref)
        except JOURNAL_ERRORS as exc:
            typer.echo(f"  journal indisponible ({type(exc).__name__})", err=True)
            complete = False
            continue
        complete = complete and state is not None
        for stop in stops:
            typer.echo(
                f"  {stop.command_id} {stop.level.value} {stop.origin.value} "
                f"{stop.issued_at:%Y-%m-%d %H:%M:%S} UTC {stop.reason}"
            )
    if not complete:
        raise typer.Exit(INCOMPLETE)


@kill_switch_app.command("sync")
def sync(
    common: CommonOption,
    journal: JournalOption = DEFAULT_JOURNAL,
    accounts: AccountsOption = DEFAULT_ACCOUNTS,
    keys: KeysOption = DEFAULT_KEYS,
) -> None:
    """Remet le journal et les verrous en accord ; ne lève aucun arrêt."""
    switch, _ = _open(journal, common, accounts, keys)
    _report(switch.sync())
    typer.echo("Journal et verrous en accord.")


@kill_switch_app.command("draft")
def draft(
    common: CommonOption,
    out_dir: Annotated[Path, typer.Option("--out-dir", help="Dossier des brouillons, un par arrêt.")],
    hours: Annotated[int, typer.Option("--hours", min=1, max=24, help="Validité du document.")] = 24,
    journal: JournalOption = DEFAULT_JOURNAL,
    accounts: AccountsOption = DEFAULT_ACCOUNTS,
) -> None:
    """Prépare un brouillon de réarmement par arrêt actif. Un brouillon non signé ne lève rien."""
    switch, known = _open(journal, common, accounts)
    stops: dict[KillSwitchCommand, list[str]] = {}
    try:
        for ref in known:
            for stop in switch.active_stops(ref):
                stops.setdefault(stop, []).append(ref)
    except JOURNAL_ERRORS as exc:
        raise _fail(f"journal indisponible ({type(exc).__name__})") from exc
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
            raise _fail(f"{path} existe déjà : aucune réécriture")
        path.write_text(
            yaml.safe_dump(document.model_dump(mode="json"), allow_unicode=True, sort_keys=False), encoding="utf-8"
        )
        typer.echo(f"{path} : lève {stop.level.value} ({stop.origin.value}) pour {', '.join(refs)}")
    typer.echo(f"{len(stops)} brouillon(s), à relire puis à signer sur le poste du propriétaire.")


@kill_switch_app.command("rearm")
def rearm(
    source: Annotated[Path, typer.Option("--in", help="Enveloppe signée (JSON).")],
    common: CommonOption,
    journal: JournalOption = DEFAULT_JOURNAL,
    accounts: AccountsOption = DEFAULT_ACCOUNTS,
    keys: KeysOption = DEFAULT_KEYS,
) -> None:
    """Lève l'arrêt visé par une enveloppe signée du propriétaire, une seule fois."""
    switch, _ = _open(journal, common, accounts, keys)
    try:
        failures = switch.rearm(load_envelope(source), load_public_keys(keys))
    except (ConfigError, SignatureError, DocumentRefusedError, RearmRefusedError, ClockRegressionError) as exc:
        raise _fail(str(exc)) from exc
    except JOURNAL_ERRORS as exc:
        raise _fail(f"journal indisponible ({type(exc).__name__}) : arrêt toujours en vigueur") from exc
    typer.echo("Arrêt levé au vu du document signé. Vérifiez l'état : d'autres arrêts peuvent rester actifs.")
    _report(failures)
