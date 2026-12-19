"""Bibliothèque de stratégies (jalon 2.5, incrément 1) : enregistrement des versions et propositions de statut du
laboratoire, toujours au travers du registre. Règles : ``traderia.lab.library.rules``.

La lecture d'un statut passe par le journal vérifié (``verified_status``) : une anomalie (ligne du propriétaire non
vérifiable) bloque toute proposition, jamais ignorée. Un statut enregistré ne vaut jamais qualification.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Protocol
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from traderia.core.contracts.enums import ValidationStatus
from traderia.core.contracts.lab import ExperimentResult, ExperimentSpec, StrategySpec, StrategyStatusChange
from traderia.core.ids import uuid7
from traderia.core.ports import Clock
from traderia.core.status_journal import VerifiedStatus
from traderia.lab.registry.errors import LabRegistryError

from .budget import BoundBudget, VariantBudgets
from .rules import candidate_refusals, date_refusals, signal_ids, version_refusals

Variant = tuple[str, str]
"""Identité d'une variante : stratégie et version."""


class LibraryRefusedError(LabRegistryError):
    """Refus de la bibliothèque, avec toutes ses raisons."""

    def __init__(self, refusals: Sequence[str]) -> None:
        self.refusals = tuple(refusals)
        super().__init__(" ; ".join(self.refusals))


class LibraryRegistry(Protocol):
    """Ce que la bibliothèque demande au registre (``PgLabRegistry``)."""

    def register_strategy(self, spec: StrategySpec, birth: StrategyStatusChange) -> None: ...

    def strategy_versions(self, strategy_id: str) -> list[StrategySpec]: ...

    def signal_strategies(self, signals: Iterable[str]) -> list[StrategySpec]: ...

    def family_strategies(self, family: str) -> list[StrategySpec]: ...

    def family_experiments(self, family: str) -> list[ExperimentSpec]: ...

    def experiment_specs(self, experiment_ids: Iterable[UUID]) -> dict[UUID, ExperimentSpec]: ...

    def results(self, experiment_id: UUID) -> list[ExperimentResult]: ...

    def propose_status(self, change: StrategyStatusChange, previous_change_id: UUID | None) -> None: ...

    def verified_status(
        self, strategy_id: str, version: str, public_keys: Mapping[str, Ed25519PublicKey]
    ) -> VerifiedStatus: ...


class StrategyLibrary:
    def __init__(
        self,
        registry: LibraryRegistry,
        clock: Clock,
        owner_public_keys: Mapping[str, Ed25519PublicKey],
        budgets: VariantBudgets,
    ) -> None:
        self._registry = registry
        self._clock = clock
        self._keys = owner_public_keys
        self._budgets = budgets

    def family_budget(self, family: str) -> tuple[BoundBudget, frozenset[Variant]]:
        """Budget de la famille, celui en vigueur à sa première version, et variantes déjà comptées : versions
        enregistrées, tous statuts confondus, **et** versions citées par une expérience sans être à la bibliothèque."""
        versions = self._registry.family_strategies(family)
        start = min((s.created_at for s in versions), default=self._clock.now())
        registered = {(s.strategy_id, s.version) for s in versions}
        tried = {
            (e.strategy_id, e.strategy_version)
            for e in self._registry.family_experiments(family)
            if e.strategy_id is not None and e.strategy_version is not None
        }
        return self._budgets.at(start), frozenset(registered | tried)

    def register(self, spec: StrategySpec, reason: str) -> StrategyStatusChange:
        """Enregistre une version figée et sa naissance ``DRAFT``. Toute version consomme le budget de sa famille,
        générée ou écrite à la main."""
        refusals = date_refusals(spec, self._clock.now())
        existing = self._registry.strategy_versions(spec.strategy_id)
        existing += self._registry.signal_strategies(signal_ids(spec))
        refusals += version_refusals(spec, existing)
        bound, used = self.family_budget(spec.family)
        if len(used | {(spec.strategy_id, spec.version)}) > bound.budget.max_variants_per_family:
            refusals.append(f"budget épuisé : la famille {spec.family} compte déjà {len(used)} variantes")
        if refusals:
            raise LibraryRefusedError(refusals)
        birth = StrategyStatusChange(
            change_id=uuid7(),
            strategy_id=spec.strategy_id,
            version=spec.version,
            from_status=None,
            to_status=ValidationStatus.DRAFT,
            decided_at=self._clock.now(),
            decided_by="LAB_AGENT",
            reason=reason,
        )
        self._registry.register_strategy(spec, birth)
        return birth

    def status(self, strategy_id: str, version: str) -> VerifiedStatus:
        return self._registry.verified_status(strategy_id, version, self._keys)

    def propose_candidate(
        self, strategy_id: str, version: str, evidence_experiment_ids: Sequence[UUID], reason: str
    ) -> StrategyStatusChange:
        """``DRAFT`` -> ``LAB_CANDIDATE`` : candidat du laboratoire, à soumettre au propriétaire ; jamais une
        admission ni une qualification."""
        spec = self._version(strategy_id, version)
        current = self._current(strategy_id, version, allowed=(ValidationStatus.DRAFT,))
        ids = tuple(dict.fromkeys(evidence_experiment_ids))
        cited = self._registry.experiment_specs(ids)
        results = [result for experiment_id in ids for result in self._registry.results(experiment_id)]
        refusals = candidate_refusals(spec, ids, cited, results)
        if refusals:
            raise LibraryRefusedError(refusals)
        return self._propose(current, ValidationStatus.LAB_CANDIDATE, reason, ids)

    def retire(self, strategy_id: str, version: str, reason: str) -> StrategyStatusChange:
        """Retrait d'une version restée au laboratoire (``DRAFT`` ou ``LAB_CANDIDATE``) ; définitif. Une version
        admise ou qualifiée ne se retire que par le propriétaire."""
        self._version(strategy_id, version)
        current = self._current(strategy_id, version, allowed=(ValidationStatus.DRAFT, ValidationStatus.LAB_CANDIDATE))
        return self._propose(current, ValidationStatus.RETIRED, reason, ())

    def _version(self, strategy_id: str, version: str) -> StrategySpec:
        for spec in self._registry.strategy_versions(strategy_id):
            if spec.version == version:
                return spec
        raise LibraryRefusedError([f"{strategy_id} {version} inconnue de la bibliothèque"])

    def _current(self, strategy_id: str, version: str, *, allowed: tuple[ValidationStatus, ...]) -> VerifiedStatus:
        current = self.status(strategy_id, version)
        if current.critical:
            raise LibraryRefusedError(
                [f"journal des statuts de {strategy_id} {version} en anomalie : aucune proposition avant examen"]
            )
        if current.status not in allowed:
            shown = current.status.value if current.status else "aucun"
            raise LibraryRefusedError(
                [f"statut {shown} : le laboratoire ne propose ce changement que depuis {', '.join(allowed)}"]
            )
        return current

    def _propose(
        self, current: VerifiedStatus, target: ValidationStatus, reason: str, evidence: tuple[UUID, ...]
    ) -> StrategyStatusChange:
        change = StrategyStatusChange(
            change_id=uuid7(),
            strategy_id=current.strategy_id,
            version=current.version,
            from_status=current.status,
            to_status=target,
            decided_at=self._clock.now(),
            decided_by="LAB_AGENT",
            reason=reason,
            evidence_experiment_ids=evidence,
        )
        self._registry.propose_status(change, current.change_id)
        return change
