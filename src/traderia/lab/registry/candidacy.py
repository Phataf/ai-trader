"""Règles de candidature d'une stratégie (``LAB_CANDIDATE``), lues par la bibliothèque qui propose et par l'admission
qui les rejoue (ADR 0036, amendement 1, § 3). Déplacées à l'identique depuis ``traderia.lab.library.rules``, qui les
réexporte ; leur description y reste."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from uuid import UUID

from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import ExperimentResult, ExperimentSpec, StrategySpec

from .conclusions import evidence_refusals


def candidate_refusals(
    strategy: StrategySpec,
    evidence_experiment_ids: Sequence[UUID],
    cited: Mapping[UUID, ExperimentSpec],
    results: Iterable[ExperimentResult],
) -> list[str]:
    """Raisons de refuser la candidature de ``strategy`` ; ``cited`` : spécifications enregistrées des expériences
    citées, ``results`` : leurs résultats enregistrés."""
    refusals: list[str] = []
    if not evidence_experiment_ids:
        return ["une candidature cite ses expériences"]
    known = [cited[i] for i in dict.fromkeys(evidence_experiment_ids) if i in cited]
    refusals.extend(f"expérience {i} inconnue du registre" for i in evidence_experiment_ids if i not in cited)
    for spec in known:
        where = f"expérience {spec.experiment_id}"
        if (spec.strategy_id, spec.strategy_version) != (strategy.strategy_id, strategy.version):
            refusals.append(f"{where} : porte sur une autre stratégie ou une autre version")
        if spec.claim != "MARKET":
            refusals.append(f"{where} : une candidature repose sur des affirmations MARKET")
        if DataOrigin.SIMULATED in spec.data_origins:
            refusals.append(f"{where} : données SIMULATED, jamais une preuve de marché")
    if known and not any(spec.purpose == "CONFIRMATORY" for spec in known):
        refusals.append("aucune confirmation préenregistrée sur segment scellé parmi les expériences citées")
    refusals.extend(evidence_refusals(evidence_experiment_ids, results))
    return refusals


__all__ = ["candidate_refusals"]
