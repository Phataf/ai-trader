"""Commandes ``traderia sources`` : lecture et vérification hors ligne du registre des sources.

Aucun appel réseau, aucun contact fournisseur, aucune lecture de secret.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from traderia.config import ConfigError
from traderia.core.ports import SystemClock
from traderia.sources.registry import check, describe, load_registry

sources_app = typer.Typer(no_args_is_help=True, help="Registre des sources de données externes (hors ligne).")

REGISTRY = Path("config/sources/registry.yaml")


@sources_app.command("list")
def sources_list(registry: Annotated[Path, typer.Option(help="Registre des sources.")] = REGISTRY) -> None:
    """Liste les sources : statut, accès, facturation, types, droits établis, quotas et nom de clé."""
    try:
        reg = load_registry(registry)
    except ConfigError as exc:
        typer.echo(f"Refus : {exc}", err=True)
        raise typer.Exit(1) from exc
    for descriptor in reg.sources:
        typer.echo(describe(descriptor))


@sources_app.command("check")
def sources_check(registry: Annotated[Path, typer.Option(help="Registre des sources.")] = REGISTRY) -> None:
    """Vérifie le registre ; code 1 si le gestionnaire de sources ne doit pas l'exécuter."""
    try:
        findings = check(load_registry(registry), SystemClock().now().date())
    except ConfigError as exc:
        typer.echo(f"Refus : {exc}", err=True)
        raise typer.Exit(1) from exc
    for finding in findings:
        typer.echo(f"{finding.level} : {finding.message}")
    if any(f.level == "refus" for f in findings):
        raise typer.Exit(1)
    typer.echo("Registre des sources cohérent.")
