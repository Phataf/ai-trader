"""Budget de variantes par famille (``config/lab/variants.yaml``), jalon 2.5, incrément 3.

Même régime que les seuils de la 2.4 : versions en ajout seul, empreintes épinglées ici. Une famille garde le budget en
vigueur à sa première version enregistrée.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Final

import yaml
from pydantic import Field, ValidationError, model_validator

from traderia.core.contracts.base import ContractModel, UtcDatetime
from traderia.core.signing import canonical_json
from traderia.lab.registry.errors import LabRegistryError

DEFAULT_PATH: Final = Path(__file__).resolve().parents[4] / "config" / "lab" / "variants.yaml"
OWNER_MAX_VARIANTS: Final = 24
"""Plafond décidé par le propriétaire le 2026-12-08 : aucune version du fichier ne le dépasse."""
PINNED_SHA256: Final[Mapping[str, str]] = {
    "1": "67c36c035ad8448ef57b14f5b617a9cf2683b03e493800dd06775eded13c17c1",
}


class VariantBudgetError(LabRegistryError):
    """Budget illisible, modifié en place, ou absent à la date demandée."""


class VariantBudget(ContractModel):
    adopted_at: UtcDatetime
    max_variants_per_family: Annotated[int, Field(ge=1, le=OWNER_MAX_VARIANTS)]
    order_seed: Annotated[int, Field(ge=0, lt=2**63)]


class VariantBudgetFile(ContractModel):
    versions: Annotated[dict[str, VariantBudget], Field(min_length=1)]

    @model_validator(mode="after")
    def _distinct_dates(self) -> VariantBudgetFile:
        if len({item.adopted_at for item in self.versions.values()}) != len(self.versions):
            raise ValueError("deux versions adoptées au même instant")
        return self


@dataclass(frozen=True, slots=True)
class BoundBudget:
    version: str
    sha256: str
    budget: VariantBudget


@dataclass(frozen=True, slots=True)
class VariantBudgets:
    versions: Mapping[str, BoundBudget]

    def at(self, moment: datetime) -> BoundBudget:
        adopted = [item for item in self.versions.values() if item.budget.adopted_at <= moment]
        if not adopted:
            raise VariantBudgetError("aucun budget de variantes en vigueur à cette date")
        return max(adopted, key=lambda item: item.budget.adopted_at)


def budget_sha256(budget: VariantBudget) -> str:
    return hashlib.sha256(canonical_json(budget.model_dump(mode="json"))).hexdigest()


def load_variant_budgets(path: Path = DEFAULT_PATH, *, pinned: Mapping[str, str] = PINNED_SHA256) -> VariantBudgets:
    try:
        parsed = VariantBudgetFile.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
    except (OSError, yaml.YAMLError, ValidationError) as error:
        raise VariantBudgetError(f"budget de variantes illisible ({path.name}) : {error}") from error
    digests = {version: budget_sha256(budget) for version, budget in parsed.versions.items()}
    if digests != dict(pinned):
        wrong = sorted(v for v in {*digests, *pinned} if digests.get(v) != pinned.get(v))
        raise VariantBudgetError(
            f"versions {wrong} du budget modifiées, retirées ou non épinglées : ajoutez une version"
        )
    return VariantBudgets({v: BoundBudget(v, digests[v], budget) for v, budget in parsed.versions.items()})
