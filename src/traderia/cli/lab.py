"""CLI ``traderia lab`` : déclarations du registre du laboratoire (jalon 2.2).

``declare`` enregistre, sous le rôle ``tia_lab``, les équivalences d'instruments et les expositions ``DECLARED``
(données déjà vues avant le registre, par exemple l'étude du cadrage) décrites dans un fichier YAML du dépôt :

- l'empreinte de chaque document cité en preuve est **recalculée** sur le fichier du dépôt, jamais crue ;
- la révision d'une équivalence suit le registre ; une déclaration identique à la dernière révision est sautée ;
- une exposition porte un identifiant fixe : relancer ne la consigne pas deux fois, et un contenu différent sous le
  même identifiant est refusé ;
- seules les expositions ``DECLARED`` passent par ce fichier ; les autres naissent d'une exécution d'expérience ;
- ``--dry-run`` contrôle le fichier sans base (registre vide supposé).

La CLI ne propose ni n'enregistre aucun statut de stratégie ; ``declare`` ne lit aucune donnée de prix.
``import-histo-xm`` (module ``lab_import``) importe un dossier de lecture au catalogue des jeux de données.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Final, Literal

import typer
import yaml
from pydantic import ValidationError

from traderia.cli.lab_import import import_histo_xm_command
from traderia.core.ports import CheckedClock, SystemClock
from traderia.lab.registry import (
    DataExposure,
    EquivalenceIndex,
    InstrumentEquivalence,
    LabRegistryError,
    PgLabRegistry,
)
from traderia.lab.registry.exposure import check_exposure, review_equivalence
from traderia.storage.db.settings import DatabaseSecretMissingError, load_database_settings, make_engine
from traderia.vault import open_secret_store

LAB_ROLE: Final = "tia_lab"
FILE_KEYS: Final = frozenset({"declared_by", "documents", "equivalences", "exposures"})

lab_app = typer.Typer(no_args_is_help=True, help="Laboratoire : déclarations au registre et import de jeux de données.")
lab_app.command("import-histo-xm")(import_histo_xm_command)


class DeclarationError(LabRegistryError):
    """Fichier de déclarations refusé (forme, preuve non vérifiée, conflit avec le registre)."""


@dataclass(frozen=True)
class DeclarationPlan:
    """Ce qu'un fichier ajoute au registre, et ce qu'il y trouve déjà."""

    equivalences: tuple[InstrumentEquivalence, ...]
    exposures: tuple[DataExposure, ...]
    skipped: tuple[str, ...]


def read_declarations(path: Path, repository: Path) -> dict[str, Any]:
    """Lit le fichier (scalaires en texte, validés ensuite par les contrats) et vérifie l'empreinte de chaque document
    cité, recalculée sur le fichier du dépôt."""
    data = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.BaseLoader)  # noqa: S506 - BaseLoader : texte seul
    if not isinstance(data, dict) or not set(data) <= FILE_KEYS or "declared_by" not in data:
        raise DeclarationError(f"{path} : champs attendus {sorted(FILE_KEYS)}, declared_by obligatoire")
    root = repository.resolve()
    documents = data.get("documents") or {}
    if not isinstance(documents, dict):
        raise DeclarationError("documents : chemin du dépôt -> empreinte SHA-256")
    for relative, expected in documents.items():
        file = (root / relative).resolve()
        if not file.is_relative_to(root) or not file.is_file():
            raise DeclarationError(f"document introuvable dans le dépôt : {relative}")
        actual = hashlib.sha256(file.read_bytes()).hexdigest()
        if actual != expected:
            raise DeclarationError(f"{relative} : empreinte {actual} au lieu de {expected}")
    return data


def _model[M: (InstrumentEquivalence, DataExposure)](kind: type[M], data: dict[str, Any]) -> M:
    try:
        return kind.model_validate_json(json.dumps(data, default=str))
    except ValidationError as error:
        raise DeclarationError(f"{kind.__name__} refusée : {error}") from error


def plan_declarations(
    data: dict[str, Any], index: EquivalenceIndex, prior: Sequence[DataExposure], now: datetime
) -> DeclarationPlan:
    """Construit les déclarations à enregistrer, contrôlées par les mêmes règles que le registre."""
    documents: dict[str, str] = data.get("documents") or {}
    equivalences: list[InstrumentEquivalence] = []
    exposures: list[DataExposure] = []
    skipped: list[str] = []
    for item in data.get("equivalences") or []:
        if not isinstance(item, dict) or {"revision", "declared_at", "declared_by", "evidence_sha256"} & set(item):
            raise DeclarationError("équivalence : révision, date, déclarant et empreinte viennent de la CLI")
        evidence: dict[str, Any] = {}
        if item.get("evidence_kind") in ("DOCUMENT", "DATASET"):
            if item.get("evidence_ref") not in documents:
                raise DeclarationError(f"preuve non vérifiée : {item.get('evidence_ref')} absent de documents")
            evidence["evidence_sha256"] = documents[item["evidence_ref"]]
        known = (*index.equivalences, *equivalences)
        same = [e for e in known if (e.price_source, e.symbol) == (item.get("price_source"), item.get("symbol"))]
        latest = max(same, key=lambda e: e.revision, default=None)
        if latest is not None and latest.underlying == item.get("underlying"):
            skipped.append(f"équivalence {latest.instrument.key} -> {latest.underlying} (révision {latest.revision})")
            continue
        revision = latest.revision + 1 if latest is not None else 1
        fields = {**item, **evidence, "revision": revision, "declared_by": data["declared_by"], "declared_at": now}
        equivalence = _model(InstrumentEquivalence, fields)
        review_equivalence(equivalence, known)
        equivalences.append(equivalence)
    merged = EquivalenceIndex((*index.equivalences, *equivalences))
    by_id = {e.exposure_id: e for e in prior}
    for item in data.get("exposures") or []:
        if not isinstance(item, dict) or item.get("role") != "DECLARED" or "exposed_at" in item:
            raise DeclarationError("exposition : rôle DECLARED seulement, date fixée par la CLI")
        exposure = _model(DataExposure, {**item, "exposed_at": now})
        existing = by_id.get(exposure.exposure_id)
        if existing is not None:
            if existing.model_dump(exclude={"exposed_at"}) != exposure.model_dump(exclude={"exposed_at"}):
                raise DeclarationError(f"exposition {exposure.exposure_id} déjà consignée avec un autre contenu")
            skipped.append(f"exposition {exposure.exposure_id} (déjà consignée)")
            continue
        check_exposure(exposure, (*prior, *exposures), merged)
        exposures.append(exposure)
    return DeclarationPlan(tuple(equivalences), tuple(exposures), tuple(skipped))


def apply_plan(registry: PgLabRegistry, plan: DeclarationPlan) -> None:
    """Enregistre les équivalences, puis les expositions (chacune contrôlée encore par le registre et la base).
    Une interruption laisse un état cohérent : relancer reprend où l'enregistrement s'est arrêté."""
    for equivalence in plan.equivalences:
        registry.declare_equivalence(equivalence)
    for exposure in plan.exposures:
        registry.record_exposure(exposure)


def _report(plan: DeclarationPlan, verb: str) -> None:
    for e in plan.equivalences:
        typer.echo(f"{verb} : équivalence {e.instrument.key} -> {e.underlying} (révision {e.revision})")
    for x in plan.exposures:
        names = ", ".join(i.key for i in x.instruments)
        typer.echo(
            f"{verb} : exposition {x.exposure_id} {x.scope}/{x.claim} [{x.start:%Y-%m-%d}, {x.end:%Y-%m-%d}[ {names}"
        )
    for line in plan.skipped:
        typer.echo(f"Déjà au registre : {line}")


@lab_app.command("declare")
def declare(
    file: Annotated[Path, typer.Argument(help="Fichier YAML de déclarations du dépôt.")],
    *,
    dry_run: Annotated[bool, typer.Option("--dry-run", help="Contrôle sans base (registre vide supposé).")] = False,
    repository: Annotated[Path, typer.Option("--repository", help="Racine du dépôt (documents cités).")] = Path(),
    store: Annotated[Literal["auto", "keyring", "dpapi-file"], typer.Option("--store")] = "auto",
    directory: Annotated[Path, typer.Option("--dir", help="Répertoire du repli DPAPI.")] = Path("vault"),
    settings_path: Annotated[Path, typer.Option("--settings")] = Path("config/storage/database.yaml"),
) -> None:
    """Déclare les équivalences d'instruments et les expositions DECLARED d'un fichier, sous le rôle tia_lab."""
    now = CheckedClock(SystemClock()).now()
    try:
        data = read_declarations(file, repository)
        if dry_run:
            _report(plan_declarations(data, EquivalenceIndex(()), (), now), "À déclarer")
            return
        settings = load_database_settings(settings_path)
        engine = make_engine(settings, LAB_ROLE, open_secret_store(store, directory)[1])
    except (LabRegistryError, DatabaseSecretMissingError) as error:
        typer.echo(f"Refus : {error}", err=True)
        raise typer.Exit(1) from error
    try:
        registry = PgLabRegistry(engine)
        plan = plan_declarations(data, registry.equivalences(), registry.exposures(), now)
        apply_plan(registry, plan)
        _report(plan, "Déclaré")
    except LabRegistryError as error:
        typer.echo(f"Refus : {error}", err=True)
        raise typer.Exit(1) from error
    finally:
        engine.dispose()
