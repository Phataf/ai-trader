"""Commandes ``traderia models`` : lecture et vérification hors ligne du registre des modèles et des budgets d'IA, et
inscription au registre des dépenses d'IA.

Aucune connexion à un fournisseur, aucun appel payant, aucune lecture de secret. L'inscription n'écrit qu'avec
``--write``, par les fonctions d'écriture limitées de la base ; elle reste fermée tant que son vérificateur et son
écrivain ne sont pas branchés.
"""

from __future__ import annotations

from collections.abc import Callable
from enum import StrEnum
from pathlib import Path
from typing import Annotated
from uuid import UUID

import typer

from traderia.config import ConfigError
from traderia.core.ports import SystemClock
from traderia.models_gateway.caps import verify_authorization
from traderia.models_gateway.config import check, check_tariffs, load_budget_policy, load_registry
from traderia.models_gateway.spend_authorization import SpendRefusedError
from traderia.models_gateway.spend_inscription import (
    RAW_MAX_BYTES,
    InscriptionBindings,
    create_identity,
    inscribe_document,
)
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


def _unbound() -> InscriptionBindings:
    raise SpendRefusedError(
        "vérificateur de l'enveloppe signée (N7-3) et écrivain PostgreSQL non branchés : rien n'est vérifié ni inscrit"
    )


# Branchement de l'inscription : fermé tant que le vérificateur de production et l'écrivain sous ``tia_spend_admin``
# n'existent pas. Les tests le remplacent par des clés éphémères et un faux écrivain.
INSCRIPTION_BINDINGS: Callable[[], InscriptionBindings] = _unbound


class DocumentKind(StrEnum):
    authorization = "authorization"
    revocation = "revocation"


def _refuse(exc: Exception) -> typer.Exit:
    typer.echo(f"Refus : {exc}", err=True)
    return typer.Exit(1)


@models_app.command("inscribe")
def models_inscribe(
    document: Annotated[Path, typer.Option(help="Document signé : autorisation ou révocation.")],
    kind: Annotated[DocumentKind, typer.Option(help="Genre du document.")] = DocumentKind.authorization,
    deployment_id: Annotated[
        UUID | None, typer.Option("--deployment-id", help="Installation attendue, pour une autorisation.")
    ] = None,
    write: Annotated[bool, typer.Option("--write", help="Inscrire ; sans cette option, vérifier seulement.")] = False,
) -> None:
    """Vérifie un document signé contre le registre, puis l'inscrit avec ``--write`` ; code 1 au moindre refus."""
    try:
        bindings = INSCRIPTION_BINDINGS()
        with document.open("rb") as handle:
            raw = handle.read(RAW_MAX_BYTES + 1)
        report = inscribe_document(
            raw,
            kind="AUTHORIZATION" if kind is DocumentKind.authorization else "REVOCATION",
            verifier=bindings.verifier,
            register=bindings.register,
            clock=bindings.clock,
            writer=bindings.writer if write else None,
            deployment_id=deployment_id,
        )
    except (SpendRefusedError, OSError) as exc:
        raise _refuse(exc) from exc
    for line in report.lines():
        typer.echo(line)


@models_app.command("create-identity")
def models_create_identity(
    deployment_id: Annotated[UUID, typer.Option("--deployment-id", help="Identité de l'installation.")],
    write: Annotated[bool, typer.Option("--write", help="Inscrire ; sans cette option, rien n'est écrit.")] = False,
) -> None:
    """Inscrit une nouvelle identité de l'installation avec ``--write`` (geste du propriétaire)."""
    try:
        bindings = INSCRIPTION_BINDINGS()
        lines = create_identity(deployment_id, writer=bindings.writer if write else None)
    except SpendRefusedError as exc:
        raise _refuse(exc) from exc
    for line in lines:
        typer.echo(line)
