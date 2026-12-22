"""``traderia lab import-histo-xm`` : un dossier de lecture HISTO-XM entre au catalogue des jeux de données.

La commande lit le dossier du manifeste et le fichier de licence, rien d'autre : ni terminal, ni coffre-fort, ni base.
Elle n'écrit que dans le catalogue donné, hors de tout dépôt. La licence vient d'un fichier que le propriétaire écrit ;
la commande n'en compose aucun champ. ``--dry-run`` fait le même import dans un dossier temporaire qu'elle crée puis
retire : tous les refus sont joués et le catalogue n'est pas écrit."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Annotated, Literal

import typer
import yaml
from pydantic import ValidationError

from traderia.core.contracts.lab import DatasetLicence
from traderia.core.ports import CheckedClock, SystemClock
from traderia.lab.data import DatasetCatalog, LabDataError, TimeBasis
from traderia.lab.data.external import import_histo_xm


def _check_destination(catalog: Path, reading: Path) -> None:
    target = catalog.resolve()
    if target.is_relative_to(reading.resolve()):
        raise LabDataError("catalogue dans le dossier de la lecture : ce dossier reste tel quel")
    if any((folder / ".git").exists() for folder in (target, *target.parents)):
        raise LabDataError("catalogue dans un dépôt : les données restent hors du dépôt")


def _licence(path: Path) -> DatasetLicence:
    return DatasetLicence.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def _time_basis(server_ny_offset: int) -> TimeBasis:
    try:
        return TimeBasis("SERVER_NY_OFFSET", server_ny_offset)
    except ValueError as error:  # le seul refus de cette convention : un décalage hors plage
        raise LabDataError("--server-ny-offset hors plage : un nombre d'heures de -12 à 14") from error


def import_histo_xm_command(
    directory: Annotated[Path, typer.Argument(help="Dossier de la lecture HISTO-XM (manifest.json et CSV).")],
    *,
    catalog_root: Annotated[Path, typer.Option("--catalog", help="Racine du catalogue, hors de tout dépôt.")],
    licence_path: Annotated[Path, typer.Option("--licence", help="Fichier YAML de licence écrit par le propriétaire.")],
    dataset_id: Annotated[str, typer.Option("--dataset-id")],
    version: Annotated[str, typer.Option("--version")],
    title: Annotated[str, typer.Option("--title")],
    server_ny_offset: Annotated[
        int, typer.Option("--server-ny-offset", help="Heure du serveur moins heure de New York, en heures (D12).")
    ],
    timeframe: Annotated[Literal["M15", "M1"], typer.Option("--timeframe")] = "M15",
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Montre l'import sans écrire le catalogue.")] = False,
) -> None:
    """Importe une unité d'un dossier HISTO-XM (``--dry-run`` d'abord)."""
    try:
        _check_destination(catalog_root, directory)
        catalog = DatasetCatalog(catalog_root)
        if catalog.exists(dataset_id, version):
            raise LabDataError(f"version déjà enregistrée : {dataset_id} {version}")
        licence = _licence(licence_path)
        with tempfile.TemporaryDirectory(prefix="traderia-essai-import-") as scratch:
            descriptor, report = import_histo_xm(
                DatasetCatalog(Path(scratch)) if dry_run else catalog,
                directory,
                dataset_id=dataset_id,
                version=version,
                title=title,
                timeframe=timeframe,
                time_basis=_time_basis(server_ny_offset),
                licence=licence,
                clock=CheckedClock(SystemClock()),
            )
    except (LabDataError, ValidationError, yaml.YAMLError, UnicodeError, OSError) as error:
        typer.echo(f"Refus : {error}", err=True)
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
    if dry_run:
        typer.echo("Essai : rien n'a été importé.")
    else:
        typer.echo(f"Empreinte du contenu : {descriptor.content_sha256}")
