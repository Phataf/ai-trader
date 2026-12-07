"""Conclusions refusées par le registre (``traderia.lab.registry.conclusions``) : un résultat dont la prudence des
coûts d'exécution n'est pas vérifiée ne conclut pas sur les marchés et ne fonde ni une connaissance MARKET
confirmée ni un modèle de régime validé (coordination, 2026-12-07)."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

from tests.contract.test_lab_contracts import knowledge, regime, result_data
from traderia.core.contracts.lab import ExperimentResult
from traderia.lab.registry import (
    conclusion_refusals,
    evidence_refusals,
    knowledge_refusals,
    regime_refusals,
)

EXPERIMENT = uuid4()
OTHER = uuid4()


def result(experiment_id: UUID = EXPERIMENT, prudence: str | None = None, **changes: Any) -> ExperimentResult:
    metrics: dict[str, Any] = {"mean-r": 0.1}
    if prudence is not None:
        metrics["execution_prudence"] = prudence
    data = result_data(experiment_id=experiment_id, decision="SUPPORTED", metrics=metrics)
    return ExperimentResult.model_validate({**data, **changes})


def test_an_unverified_result_concludes_nothing_on_markets_either_way() -> None:
    for decision in ("SUPPORTED", "NOT_SUPPORTED"):
        assert conclusion_refusals(result(prudence="UNVERIFIED", decision=decision))
        assert conclusion_refusals(result(prudence="VERIFIED", decision=decision)) == []
        assert conclusion_refusals(result(decision=decision)) == []
    assert conclusion_refusals(result(prudence="UNVERIFIED", decision="INCONCLUSIVE")) == []


def test_each_cited_experiment_needs_a_standing_supported_verified_result() -> None:
    supported = result()
    assert evidence_refusals([EXPERIMENT], [supported]) == []
    assert evidence_refusals([EXPERIMENT], [result(prudence="VERIFIED")]) == []
    assert evidence_refusals([EXPERIMENT], []) != []
    assert evidence_refusals([EXPERIMENT], [result(decision="NOT_SUPPORTED")]) != []
    assert evidence_refusals([EXPERIMENT], [result(decision="INCONCLUSIVE", prudence="UNVERIFIED")]) != []
    # Construit sans passer par le registre, qui le refuserait : la règle ne s'y fie pas.
    assert evidence_refusals([EXPERIMENT], [result(prudence="UNVERIFIED")]) != []
    invalidation = result(
        status="INVALIDATED", decision="INCONCLUSIVE", supersedes_result_id=supported.result_id, analysis="erreur"
    )
    assert evidence_refusals([EXPERIMENT], [supported, invalidation]) != []
    assert evidence_refusals([EXPERIMENT], [supported, invalidation, result()]) == []
    refusals = evidence_refusals([EXPERIMENT, OTHER], [supported, result(OTHER, decision="NOT_SUPPORTED")])
    assert len(refusals) == 1 and str(OTHER) in refusals[0]


def test_supported_market_knowledge_and_validated_regimes_rest_on_concluding_verified_results() -> None:
    entry = knowledge(status="SUPPORTED", evidence_experiment_ids=(EXPERIMENT,))
    assert knowledge_refusals(entry, [result()]) == []
    assert knowledge_refusals(entry, [result(prudence="UNVERIFIED")]) != []
    assert knowledge_refusals(knowledge(evidence_experiment_ids=(EXPERIMENT,)), []) == []  # REFUTED : hors règle
    technical = knowledge(
        status="SUPPORTED", claim="TECHNICAL", data_origins=("SIMULATED",), evidence_experiment_ids=(EXPERIMENT,)
    )
    assert knowledge_refusals(technical, []) == []
    validated = regime(validation="VALIDATED", experiment_id=EXPERIMENT)
    assert regime_refusals(validated, [result()]) == []
    assert regime_refusals(validated, [result(prudence="UNVERIFIED")]) != []
    assert regime_refusals(validated, []) != []
    assert regime_refusals(regime(), []) == []  # EXPERIMENTAL : hors règle
