"""Commandes ``traderia models`` : lecture et vérification hors ligne du registre des modèles et des budgets d'IA.

Aucune connexion à un fournisseur, aucun appel payant, aucune lecture de secret.
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from traderia.config import ConfigError
from traderia.core.ports import SystemClock
from traderia.models_gateway.caps import verify_authorization
from traderia.models_gateway.config import check, check_tariffs, load_budget_policy, load_registry
from traderia.models_gateway.tariffs import load_tariffs

models_app = typer.Typer(no_args_is_help=True, help="Registre des modèles d'IA et budgets (hors ligne).")

REGISTRY = Path("config/models/registry.yaml")
BUDGET = Path("config/models/budget.yaml")
AUTHORIZATION = Path("config/models/authorization.yaml")
TARIFFS = Path("config/models/tariffs.anthropic.yaml")


@models_app.command("list")
def models_list(registry: Annotated[Path, typer.Option(help="Registre des modèles.")] = REGISTRY) -> None:
    """Liste les modèles : statut, rôles, classes de données, date de connaissance et prix."""
    try:
        reg = load_registry(registry)
    except ConfigError as exc:
        typer.echo(f"Refus : {exc}", err=True)
        raise typer.Exit(1) from exc
    for e in reg.entries:
        cutoff = e.knowledge_cutoff.isoformat() if e.knowledge_cutoff else "inconnue"
        where = "distant" if e.sends_data_off_host else "local"
        typer.echo(
            f"{e.model_ref} [{e.status}, {where}] rôles={','.join(e.allowed_roles)} "
            f"données={','.join(e.allowed_data_classes)} connaissance={cutoff} "
            f"prix={e.price_input_per_mtok_usd}/{e.price_output_per_mtok_usd} USD par Mjetons"
            + (f" repli={e.fallback_model_ref}" if e.fallback_model_ref else "")
        )


@models_app.command("check")
def models_check(
    registry: Annotated[Path, typer.Option(help="Registre des modèles.")] = REGISTRY,
    budget: Annotated[Path, typer.Option(help="Politique de budgets.")] = BUDGET,
    tariffs: Annotated[Path, typer.Option(help="Relevé de tarifs daté.")] = TARIFFS,
) -> None:
    """Vérifie le registre et la politique de budgets ; code 1 si la passerelle refuserait de démarrer."""
    try:
        models = load_registry(registry)
        findings = check(models, load_budget_policy(budget))
        findings += check_tariffs(models, load_tariffs(tariffs), SystemClock().now())
    except ConfigError as exc:
        typer.echo(f"Refus : {exc}", err=True)
        raise typer.Exit(1) from exc
    for finding in findings:
        typer.echo(f"{finding.level} : {finding.message}")
    if any(f.level == "refus" for f in findings):
        raise typer.Exit(1)
    typer.echo("Registre et budgets cohérents.")


@models_app.command("authorization")
def models_authorization(
    authorization: Annotated[Path, typer.Option(help="Autorisation de dépense d'IA.")] = AUTHORIZATION,
    previous_sha256: Annotated[
        str | None, typer.Option("--previous-sha256", help="Empreinte du dernier déploiement, pour la comparaison.")
    ] = None,
) -> None:
    """Vérifie l'autorisation comme au déploiement (fermée) ; code 1 si elle est refusée. Hors ligne, sans base."""
    try:
        report = verify_authorization(authorization, clock=SystemClock(), previous_sha256=previous_sha256)
    except ConfigError as exc:
        typer.echo(f"Refus : {exc}", err=True)
        raise typer.Exit(1) from exc
    for line in report.lines():
        typer.echo(line)
