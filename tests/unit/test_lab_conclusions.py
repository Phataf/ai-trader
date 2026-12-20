"""Conclusions refusées par le registre (``traderia.lab.registry.conclusions``) : un résultat dont la prudence des
coûts d'exécution n'est pas vérifiée ne conclut pas sur les marchés (coordination, 2026-12-07), et seul un résultat de
prudence **justifiée par le type de preuve** fonde une connaissance MARKET confirmée ou un modèle de régime validé
(jalon 2.4) : ``VERIFIED`` avec des coûts partiellement déclarés et jugés, ou ``NOT_APPLICABLE`` avec des coûts tous
mesurés. ``NOT_APPLICABLE`` n'est jamais une échappatoire : sur des coûts déclarés (données simulées), il ne prouve
rien ; une clé absente, nulle ou inconnue non plus."""

from __future__ import annotations

from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.contract.test_lab_contracts import knowledge, regime, result_data
from traderia.core.contracts.lab import ExperimentResult
from traderia.lab.registry import (
    EVIDENCE_PRUDENCE,
    conclusion_refusals,
    evidence_refusals,
    has_evidence_prudence,
    knowledge_refusals,
    regime_refusals,
)

EXPERIMENT = uuid4()
OTHER = uuid4()
MISSING = "<absente>"
"""Sentinelle : la clé n'est pas écrite (``None`` l'écrit nulle)."""


def result(
    experiment_id: UUID = EXPERIMENT,
    prudence: str | None = "VERIFIED",
    costs: str | None = "PARTIALLY_DECLARED",
    **changes: Any,
) -> ExperimentResult:
    """Par défaut, un résultat soutenu de prudence justifiée (historique XM, valeurs déclarées jugées)."""
    metrics: dict[str, Any] = {"mean-r": 0.1, "server_day_measured": True, "data_quality_resolved": True}
    if prudence != MISSING:
        metrics["execution_prudence"] = prudence
    if costs != MISSING:
        metrics["execution_costs"] = costs
    data = result_data(experiment_id=experiment_id, decision="SUPPORTED", metrics=metrics)
    return ExperimentResult.model_validate({**data, **changes})


def test_an_unverified_result_concludes_nothing_on_markets_either_way() -> None:
    for decision in ("SUPPORTED", "NOT_SUPPORTED"):
        assert conclusion_refusals(result(prudence="UNVERIFIED", decision=decision))
        assert conclusion_refusals(result(prudence="VERIFIED", decision=decision)) == []
        # enregistrable sans prudence écrite, mais jamais une preuve (test suivant)
        assert conclusion_refusals(result(prudence=MISSING, costs=MISSING, decision=decision)) == []
    assert conclusion_refusals(result(prudence="UNVERIFIED", decision="INCONCLUSIVE")) == []


def test_only_the_two_justified_pairs_are_evidence() -> None:
    assert {("VERIFIED", "PARTIALLY_DECLARED"), ("NOT_APPLICABLE", "MEASURED")} == EVIDENCE_PRUDENCE
    assert has_evidence_prudence(result(prudence="VERIFIED", costs="PARTIALLY_DECLARED"))
    assert has_evidence_prudence(result(prudence="NOT_APPLICABLE", costs="MEASURED"))


@pytest.mark.parametrize(
    ("prudence", "costs", "why"),
    [
        ("NOT_APPLICABLE", "DECLARED", "données simulées : rien à juger, aucune preuve"),
        ("NOT_APPLICABLE", "PARTIALLY_DECLARED", "valeurs déclarées sur historique XM : jamais sans objet"),
        ("NOT_APPLICABLE", MISSING, "sans objet sans l'origine des coûts"),
        ("VERIFIED", "DECLARED", "vérifiée sans aucune valeur XM : incohérent"),
        ("VERIFIED", "MEASURED", "vérifiée sans valeur déclarée à juger : incohérent"),
        ("VERIFIED", MISSING, "vérifiée sans l'origine des coûts"),
        ("UNVERIFIED", "PARTIALLY_DECLARED", "non vérifiée"),
        (MISSING, "MEASURED", "prudence absente"),
        (MISSING, MISSING, "rien d'écrit"),
        (None, "MEASURED", "prudence nulle"),
        ("verified", "PARTIALLY_DECLARED", "valeur inconnue (casse)"),
        ("", "MEASURED", "valeur vide"),
        ("NOT_APPLICABLE", "measured", "origine des coûts inconnue"),
    ],
)
def test_any_other_pair_is_never_evidence(prudence: str | None, costs: str | None, why: str) -> None:
    candidate = result(prudence=prudence, costs=costs)
    assert not has_evidence_prudence(candidate), why
    assert evidence_refusals([EXPERIMENT], [candidate]) != [], why
    entry = knowledge(status="SUPPORTED", evidence_experiment_ids=(EXPERIMENT,))
    assert knowledge_refusals(entry, [candidate]) != [], why
    assert regime_refusals(regime(validation="VALIDATED", experiment_id=EXPERIMENT), [candidate]) != [], why


def test_each_cited_experiment_needs_a_standing_supported_justified_result() -> None:
    supported = result()
    assert evidence_refusals([EXPERIMENT], [supported]) == []
    assert evidence_refusals([EXPERIMENT], [result(prudence="NOT_APPLICABLE", costs="MEASURED")]) == []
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


def test_supported_market_knowledge_and_validated_regimes_rest_on_concluding_justified_results() -> None:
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
