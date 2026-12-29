"""``traderia lab import-histo-xm`` : un dossier de lecture HISTO-XM entre au catalogue des jeux de données.

La commande lit le dossier du manifeste et le fichier de licence, rien d'autre : ni terminal, ni coffre-fort, ni base.
Elle n'écrit que dans le catalogue donné, hors de tout dépôt. La licence vient d'un fichier que le propriétaire écrit ;
la commande n'en compose aucun champ. ``--dry-run`` fait le même import dans un dossier temporaire qu'elle crée puis
retire : tous les refus sont joués et le catalogue n'est pas écrit. Un refus ne recopie rien de ce que la commande a lu
(barres, manifeste, licence) : il nomme un fichier, une ligne ou un champ, et le motif."""

from __future__ import annotations

import csv
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from typing import Annotated, Final, Literal

import typer
import yaml
from pydantic import ValidationError

from traderia.cli.lab_day_counts import report_lines
from traderia.core.contracts.lab import DatasetDescriptor, DatasetLicence
from traderia.core.ports import CheckedClock, SystemClock
from traderia.lab.backtest.day_counts import read_day_counts
from traderia.lab.data import CsvFormatError, DatasetCatalog, LabDataError, TimeBasis
from traderia.lab.data.external import import_histo_xm
from traderia.storage.market import TIMEFRAMES

_FIELDS: Final = frozenset({*DatasetLicence.model_fields, *DatasetDescriptor.model_fields})


def _reason(error: Exception) -> str:
    """Motif d'un refus, sans aucune valeur lue dans les fichiers."""
    if isinstance(error, ValidationError):  # ni valeur reçue, ni nom de champ inconnu : ils viennent du fichier
        found = []
        for item in error.errors(include_url=False, include_context=False, include_input=False):
            names = [str(part) for part in item["loc"] if part in _FIELDS]
            where = ".".join(names) or ("champ inconnu" if item["loc"] else "ensemble")
            found.append(f"{where} ({item['type']})")
        return f"{error.title} refusé : {', '.join(found)}"
    if isinstance(error, yaml.YAMLError):
        mark = getattr(error, "problem_mark", None)
        where = f", ligne {mark.line + 1}, colonne {mark.column + 1}" if mark else ""
        return f"fichier de licence illisible (YAML){where}"
    if isinstance(error, UnicodeError):
        return "fichier illisible : UTF-8 attendu"
    if isinstance(error, LabDataError | CsvFormatError | csv.Error | OSError):
        return str(error)  # nos messages, sans valeur lue ; ceux du système ne citent que des chemins
    return f"valeur illisible ({type(error).__name__})"


def _check_destination(catalog: Path, reading: Path) -> None:
    target = catalog.resolve()
    if target.is_relative_to(reading.resolve()):
        raise LabDataError("catalogue dans le dossier de la lecture : ce dossier reste tel quel")
    if any((folder / ".git").exists() for folder in (target, *target.parents)):
        raise LabDataError("catalogue dans un dépôt : les données restent hors du dépôt")


def _licence(path: Path) -> DatasetLicence:
    return DatasetLicence.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def _time_basis(server_ny_offset: int | None) -> TimeBasis:
    """Base déclarée par la commande ; ``None`` désigne l'Europe de l'Est."""
    if server_ny_offset is None:
        return TimeBasis("SERVER_EASTERN_EUROPE")
    try:
        return TimeBasis("SERVER_NY_OFFSET", server_ny_offset)
    except ValueError as error:  # le seul refus de cette convention : un décalage hors plage
        raise LabDataError("--server-ny-offset hors plage : un nombre d'heures de -12 à 14") from error


def _cut(text: str | None) -> datetime | None:
    """Date de coupure ; son fuseau est exigé par l'import lui-même."""
    if text is None:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError as error:
        raise LabDataError("--before : date et heure au format ISO 8601, avec fuseau") from error


def _day_lines(catalog: DatasetCatalog, descriptor: DatasetDescriptor, unit: timedelta) -> tuple[str, ...]:
    """Comptes de jours des barres gardées. Ils informent seulement : leur échec ne défait pas un import fait."""
    companion = catalog.version_dir(descriptor.dataset_id, descriptor.version) / descriptor.companion_files[0].path
    try:
        counts = read_day_counts(companion, unit)
    except (LabDataError, OSError, ValueError) as error:
        return (f"Comptes de jours indisponibles : {_reason(error)}",)
    return report_lines(counts)


def import_histo_xm_command(
    directory: Annotated[Path, typer.Argument(help="Dossier de la lecture HISTO-XM (manifest.json et CSV).")],
    *,
    catalog_root: Annotated[Path, typer.Option("--catalog", help="Racine du catalogue, hors de tout dépôt.")],
    licence_path: Annotated[Path, typer.Option("--licence", help="Fichier YAML de licence écrit par le propriétaire.")],
    dataset_id: Annotated[str, typer.Option("--dataset-id")],
    version: Annotated[str, typer.Option("--version")],
    title: Annotated[str, typer.Option("--title")],
    server_ny_offset: Annotated[
        int | None,
        typer.Option("--server-ny-offset", help="Heure du serveur moins heure de New York, en heures (D12)."),
    ] = None,
    server_eastern_europe: Annotated[
        bool, typer.Option("--server-eastern-europe", help="Le serveur est à l'heure d'Europe de l'Est.")
    ] = False,
    timeframe: Annotated[Literal["M15", "M1"], typer.Option("--timeframe")] = "M15",
    before: Annotated[
        str | None,
        typer.Option("--before", help="Ne garder que les barres finies à cette date (à la minute, avec fuseau)."),
    ] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Montre l'import sans écrire le catalogue.")] = False,
) -> None:
    """Importe une unité d'un dossier HISTO-XM (``--dry-run`` d'abord)."""
    if (server_ny_offset is None) != server_eastern_europe:
        raise typer.BadParameter("déclarer une base et une seule : --server-ny-offset ou --server-eastern-europe")
    try:
        _check_destination(catalog_root, directory)
        catalog = DatasetCatalog(catalog_root)
        if catalog.exists(dataset_id, version):
            raise LabDataError(f"version déjà enregistrée : {dataset_id} {version}")
        licence = _licence(licence_path)
        with tempfile.TemporaryDirectory(prefix="traderia-essai-import-") as scratch:
            target = DatasetCatalog(Path(scratch)) if dry_run else catalog
            descriptor, report = import_histo_xm(
                target,
                directory,
                dataset_id=dataset_id,
                version=version,
                title=title,
                timeframe=timeframe,
                time_basis=_time_basis(server_ny_offset),
                licence=licence,
                clock=CheckedClock(SystemClock()),
                before=_cut(before),
            )
            days = _day_lines(target, descriptor, TIMEFRAMES[timeframe])
    except (LabDataError, ValueError, csv.Error, yaml.YAMLError, OSError) as error:
        typer.echo(f"Refus : {_reason(error)}", err=True)
        if dry_run:
            typer.echo("Essai : rien n'a été importé.", err=True)
        raise typer.Exit(1) from error
    typer.echo(
        f"{'À importer' if dry_run else 'Importé'} : {descriptor.dataset_id} {descriptor.version}, "
        f"{descriptor.symbols[0]} {descriptor.timeframe}, {descriptor.data_origin.value}, "
        f"source {descriptor.price_source}, {descriptor.row_count} barres"
    )
    typer.echo(f"Période (UTC) : {descriptor.period_start:%Y-%m-%d %H:%M} -> {descriptor.period_end:%Y-%m-%d %H:%M}")
    typer.echo(f"Contrôle qualité : {report.verdict}, {len(report.findings)} constat(s)")
    typer.echo(f"Notes : {descriptor.notes}")
    typer.echo("\n".join(days))
    if dry_run:
        typer.echo("Essai : rien n'a été importé.")
    else:
        typer.echo(f"Empreinte du contenu : {descriptor.content_sha256}")
