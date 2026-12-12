"""Générateur de variantes sous budget (jalon 2.5, incrément 3).

- Les valeurs viennent du ``parameter_space`` de la version de base (bornes, pas, choix), jamais d'ailleurs.
- L'ordre d'exploration est fixé par la configuration (``order_seed``) : l'appelant demande un **nombre** de variantes,
  jamais lesquelles.
- Chaque variante est une version de la bibliothèque et une exploration préenregistrée dans la famille **avant toute
  lecture de données par la famille** ; toutes partagent données, séparation, graine, test et coûts.
- Toutes comptent : budget, corrections multiples, PBO et Sharpe dégonflé lisent le registre, abandons compris.
- La génération ne confirme rien : elle n'enregistre que des explorations et n'ouvre aucun segment scellé.

Une reprise après une interruption complète la même liste : même ordre, mêmes versions.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping, Sequence
from datetime import datetime
from decimal import Decimal
from itertools import product
from typing import Final, Protocol
from uuid import UUID

from pydantic import JsonValue

from traderia.core.contracts.lab import ExperimentSpec, ParameterBound, StrategySpec
from traderia.core.ids import uuid7
from traderia.core.ports import Clock
from traderia.lab.registry.canonical import unsigned_sha256
from traderia.lab.registry.exposure import DataExposure

from .backtest import library_factory
from .service import LibraryRefusedError, LibraryRegistry, StrategyLibrary

MAX_GRID: Final = 100_000
"""Au-delà, le domaine se resserre : un ordre complet doit rester calculable."""

_PER_VARIANT: Final = frozenset({"experiment_id", "registered_at", "title", "strategy_version", "spec_sha256"})
"""Seuls champs qui distinguent les explorations d'une même famille."""


class VariantRegistry(LibraryRegistry, Protocol):
    def family_experiments(self, family: str) -> list[ExperimentSpec]: ...

    def register_experiment(self, spec: ExperimentSpec) -> ExperimentSpec: ...

    def exposures(self) -> list[DataExposure]: ...


def bound_values(bound: ParameterBound) -> tuple[JsonValue, ...]:
    """Toutes les valeurs du domaine, dans l'ordre. Un réel sans pas n'a pas de liste : refus."""
    if bound.kind == "BOOL":
        return (False, True)
    if bound.kind == "CHOICE":
        return tuple(bound.choices)
    assert bound.low is not None and bound.high is not None  # noqa: S101 (contrat)
    if bound.step is None and bound.kind == "FLOAT":
        raise LibraryRefusedError([f"paramètre {bound.name} sans pas : domaine non énumérable"])
    low, high = Decimal(str(bound.low)), Decimal(str(bound.high))
    step = Decimal(str(bound.step or 1))
    numbers = [low + step * i for i in range(int((high - low) / step) + 1)]
    return tuple(int(n) if bound.kind == "INT" else float(n) for n in numbers)


def exploration_order(base: StrategySpec, seed: int) -> Iterator[dict[str, JsonValue]]:
    """Tout le domaine de ``base``, dans un ordre qui ne dépend que de la graine et de la stratégie. Le tri se fait par
    empreinte : il ne dépend d'aucun générateur aléatoire, donc d'aucune version de Python."""
    names = [bound.name for bound in base.parameter_space]
    values = [bound_values(bound) for bound in base.parameter_space]
    size = math.prod(len(v) for v in values)
    if size > MAX_GRID:
        raise LibraryRefusedError([f"domaine de {size} combinaisons, {MAX_GRID} au plus"])
    grid = [dict(zip(names, combination, strict=True)) for combination in product(*values)]
    yield from sorted(grid, key=lambda p: unsigned_sha256([seed, base.strategy_id, p]))


def _same(parameters: Mapping[str, JsonValue]) -> str:
    """Identité d'un jeu de valeurs : 2 et 2.0 sont la même variante."""
    return unsigned_sha256({k: float(v) if type(v) is int else v for k, v in parameters.items()})


def plan_variants(
    base: StrategySpec, existing: Sequence[StrategySpec], *, total: int, seed: int, created_at: datetime
) -> list[StrategySpec]:
    """Versions à ajouter pour que ``base.strategy_id`` en compte ``total``, versions existantes comprises."""
    versions = [s for s in existing if s.strategy_id == base.strategy_id]
    taken = {_same(s.parameters) for s in versions}
    major = base.version.split(".")[0]
    minor = max(int(s.version.split(".")[1]) for s in versions if s.version.split(".")[0] == major)
    planned: list[StrategySpec] = []
    for parameters in exploration_order(base, seed):
        if len(versions) + len(planned) >= total:
            return planned
        if _same(parameters) in taken:
            continue
        minor += 1
        planned.append(
            StrategySpec.model_validate(
                {
                    **base.model_dump(),
                    "version": f"{major}.{minor}.0",
                    "parent_version": base.version,
                    "parameters": parameters,
                    "created_at": created_at,
                    "created_by": "LAB_AGENT",
                    "evidence_experiment_ids": (),
                }
            )
        )
    if len(versions) + len(planned) < total:
        raise LibraryRefusedError([f"domaine épuisé : {len(versions) + len(planned)} variantes distinctes au plus"])
    return planned


def _shared(spec: ExperimentSpec) -> dict[str, object]:
    return spec.model_dump(exclude=set(_PER_VARIANT))


class VariantGenerator:
    def __init__(self, library: StrategyLibrary, registry: VariantRegistry, clock: Clock) -> None:
        self._library = library
        self._registry = registry
        self._clock = clock

    def preregister(self, template: ExperimentSpec, *, total: int) -> tuple[ExperimentSpec, ...]:
        """Porte à ``total`` le nombre de variantes de la stratégie de ``template`` (version de base comprise) et
        préenregistre une exploration par variante. Tous les contrôles précèdent la première écriture."""
        versions = self._registry.strategy_versions(template.strategy_id or "")
        base = next((s for s in versions if s.version == template.strategy_version), None)
        if base is None:
            raise LibraryRefusedError(["la version de base de l'expérience modèle n'est pas enregistrée"])
        library_factory(base)  # une variante que le code n'exécute pas gaspillerait un essai
        experiments = self._registry.family_experiments(base.family)
        bound, used = self._library.family_budget(base.family)
        planned = plan_variants(base, versions, total=total, seed=bound.budget.order_seed, created_at=self._clock.now())
        refusals = self._refusals(template, base, experiments)
        if used + len(planned) > bound.budget.max_variants_per_family:
            refusals.append(
                f"budget de la famille {base.family} : {used} variantes enregistrées, {len(planned)} demandées, "
                f"{bound.budget.max_variants_per_family} au plus"
            )
        if refusals:
            raise LibraryRefusedError(refusals)
        for variant in planned:
            self._library.register(variant, f"variante générée, budget {bound.version} ({bound.sha256[:12]})")
        covered = {(e.strategy_id, e.strategy_version) for e in experiments}
        return tuple(
            self._registry.register_experiment(self._experiment(template, variant))
            for variant in (*versions, *planned)
            if (variant.strategy_id, variant.version) not in covered
        )

    def _refusals(
        self, template: ExperimentSpec, base: StrategySpec, experiments: Sequence[ExperimentSpec]
    ) -> list[str]:
        refusals = []
        if (template.kind, template.purpose) != ("STRATEGY_BACKTEST", "EXPLORATORY"):
            refusals.append(
                "une variante se préenregistre comme exploration STRATEGY_BACKTEST, jamais une confirmation"
            )
        if template.family != base.family:
            refusals.append(f"l'expérience modèle appartient à la famille {base.family} de la stratégie")
        ids: set[UUID] = {e.experiment_id for e in experiments}
        if any(x.experiment_id in ids for x in self._registry.exposures()) or any(
            self._registry.results(i) for i in ids
        ):
            refusals.append(
                f"la famille {base.family} a déjà lu des données : aucune variante générée après un premier résultat"
            )
        if any(_shared(e) != _shared(template) for e in experiments):
            refusals.append("les explorations de la famille partagent données, séparation, graine, test et coûts")
        return refusals

    def _experiment(self, template: ExperimentSpec, variant: StrategySpec) -> ExperimentSpec:
        return ExperimentSpec.model_validate(
            {
                **template.model_dump(),
                "experiment_id": uuid7(),
                "registered_at": self._clock.now(),
                "title": f"{template.title} ({variant.version})",
                "strategy_version": variant.version,
                "spec_sha256": None,
            }
        )
