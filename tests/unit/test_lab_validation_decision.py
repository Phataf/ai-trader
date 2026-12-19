"""Décision statistique (plan 2.4, incrément 5) : famille complète (essais sans valeur p comptés à ``p = 1``), premier
résultat non invalidé seulement (aucune sélection a posteriori), futilité, échantillon minimal, conditions d'une
conclusion ``MARKET`` (coûts majorés, témoin aléatoire, PBO, Sharpe dégonflé, fenêtres déjà exposées), et séparation
entre conclusion de recherche et qualification prospective : un résultat historique ne qualifie jamais."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from tests.contract.test_lab_contracts import REF, T0, TEST, merged, result_data, spec_data
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import ExperimentResult, ExperimentSpec
from traderia.lab.registry import parse_futility_rule
from traderia.lab.validation import (
    QUALIFICATION_NOTE,
    FamilyMember,
    MarketEvidence,
    ValidationRuleError,
    correct_family,
    decide,
    decision_result,
    evidence_basis,
    family_members,
    is_qualification_evidence,
    load_validation_config,
    market_refusals,
    run_sequential,
    standing_result,
)

BOUND = load_validation_config().for_registration(datetime(2026, 12, 9, tzinfo=UTC))
GOOD = MarketEvidence(
    execution_prudence="VERIFIED",
    server_day_measured=True,
    data_quality_resolved=True,
    stressed_means={"SPREAD_STRESS": 0.05, "COST_MARKUP": 0.04, "COMBINED_STRESS": 0.02},
    strategy_mean=0.10,
    random_baseline_mean=-0.05,
    configurations_tested=4,
    pbo=0.05,
    deflated_sharpe=0.97,
)


def spec(**changes: Any) -> ExperimentSpec:
    return ExperimentSpec.model_validate(spec_data(**changes))


def executed(experiment_id: UUID, p_value: float | None, *, at: datetime = T0, **changes: Any) -> ExperimentResult:
    values: dict[str, Any] = {
        "experiment_id": experiment_id,
        "completed_at": at,
        "decision": "INCONCLUSIVE",
        "p_value": p_value,
        "adjusted_p_value": None,
        "correction": "NONE",
        "family_size": None,
        **changes,
    }
    return ExperimentResult.model_validate(result_data(**values))


def abandoned(experiment_id: UUID) -> ExperimentResult:
    return executed(experiment_id, None, status="ABANDONED", reproducibility=None, n_observations=0, estimate=None)


def family_of(spec_: ExperimentSpec, p_value: float, others: list[float | None]) -> Any:
    members = [FamilyMember(spec_.experiment_id, p_value), *(FamilyMember(uuid4(), p) for p in others)]
    test = spec_.primary_test
    assert test is not None
    return correct_family(members, correction=test.correction, alpha=test.alpha)


# --- recherche et qualification ---------------------------------------------------------------------------------
#
# Seul fichier de décision admis dans la liste fermée de l'étiquette XM (``test_xm_label_guard``, décision du
# propriétaire du 2026-12-08) : il prouve la branche positive de ``is_qualification_evidence`` et ses refus. Objets en
# mémoire seulement : jamais enregistrés ni écrits, aucun reçu de provenance, aucun magasin, aucun artefact produit ;
# le suivi prospectif ne cite aucun jeu de données (contrat), et le jeu « historique XM » est un nom de fixture.

XM = DataOrigin.XM_DEMO
OBSERVED: dict[str, Any] = {
    "execution_prudence": "NOT_APPLICABLE",
    "execution_costs": "MEASURED",
    "server_day_measured": True,
    "data_quality_resolved": True,
}
"""Exécution prospective : coûts observés, aucune valeur déclarée (couple justifié ``has_evidence_prudence``)."""
LABEL: dict[str, Any] = {"evidence_basis": "PROSPECTIVE_XM", "research_conclusion_only": False}


def forward() -> ExperimentSpec:
    """Suivi prospectif sur données XM postérieures à l'enregistrement (contrat : ``STRATEGY_FORWARD``)."""
    return spec(
        kind="STRATEGY_FORWARD",
        purpose="PROSPECTIVE",
        primary_test=merged(TEST, correction="HOLM"),
        data_origins=(XM,),
        datasets=(),
        split=None,
    )


def xm_history() -> ExperimentSpec:
    """Confirmation sur un historique XM : une conclusion de recherche, jamais une exécution prospective."""
    dataset = merged(REF, dataset_id="fixture-xm-history", data_origin=XM, price_source="xm-demo-fixture")
    return spec(
        purpose="CONFIRMATORY", primary_test=merged(TEST, correction="HOLM"), data_origins=(XM,), datasets=(dataset,)
    )


def decided(experiment: ExperimentSpec, origins: tuple[Any, ...] = (XM,), **metrics: Any) -> ExperimentResult:
    """Résultat de décision d'un test principal significatif, toutes les conditions MARKET tenues."""
    base = executed(experiment.experiment_id, 0.001, data_origins=origins, metrics={"mean-r": 0.1, **metrics})
    decision = decide(experiment, family=family_of(experiment, 0.001, []), sequential=None, market=GOOD, bound=BOUND)
    return decision_result(experiment, decision, base=base, result_id=uuid4(), completed_at=T0 + timedelta(1))


def test_evidence_basis_is_derived_from_the_registered_spec() -> None:
    assert evidence_basis(forward()) == "PROSPECTIVE_XM"
    assert evidence_basis(xm_history()) == "HISTORICAL"
    assert evidence_basis(spec()) == "HISTORICAL"
    simulated = spec().model_copy(update={"data_origins": (DataOrigin.SIMULATED,)})
    assert evidence_basis(simulated) == "SIMULATED"
    prospective_external = spec().model_copy(update={"purpose": "PROSPECTIVE"})
    assert evidence_basis(prospective_external) == "HISTORICAL"  # prospectif sans données XM : jamais PROSPECTIVE_XM


def test_a_supported_prospective_xm_result_is_a_qualification_piece_and_nothing_more() -> None:
    experiment = forward()
    recorded = decided(experiment, **OBSERVED)
    assert (recorded.status, recorded.decision) == ("COMPLETED", "SUPPORTED")
    assert recorded.metrics["evidence_basis"] == "PROSPECTIVE_XM"
    assert recorded.metrics["research_conclusion_only"] is False
    assert is_qualification_evidence(experiment, recorded)
    # une pièce pour la porte statistique du contrôle (ADR 0009) : le laboratoire n'écrit aucune autorisation
    assert not {"authorized", "operational", "qualified"} & set(recorded.metrics)
    # pas soutenu : rien
    short = decide(experiment, family=None, sequential=None, market=GOOD, bound=BOUND, n_observations=1)
    base = executed(experiment.experiment_id, 0.001, data_origins=(XM,), metrics=OBSERVED)
    inconclusive = decision_result(experiment, short, base=base, result_id=uuid4(), completed_at=T0 + timedelta(1))
    assert not is_qualification_evidence(experiment, inconclusive)


def test_a_supported_xm_historical_result_is_never_qualification_evidence() -> None:
    experiment = xm_history()
    recorded = decided(experiment, **OBSERVED)
    assert recorded.decision == "SUPPORTED" and recorded.metrics["evidence_basis"] == "HISTORICAL"
    assert QUALIFICATION_NOTE in recorded.analysis
    assert not is_qualification_evidence(experiment, recorded)


def test_the_prospective_label_without_a_prospective_run_proves_nothing() -> None:
    labelled = decided(xm_history(), **OBSERVED)
    labelled = labelled.model_copy(update={"metrics": {**labelled.metrics, **LABEL}})  # construit hors du registre
    assert not is_qualification_evidence(
        xm_history().model_copy(update={"experiment_id": labelled.experiment_id}), labelled
    )
    borrowed = decided(forward(), **OBSERVED)  # étiquette juste, mais d'une autre expérience prospective
    assert not is_qualification_evidence(forward(), borrowed)
    raw = executed(
        forward().experiment_id, 0.001, decision="SUPPORTED", data_origins=(XM,), metrics={**OBSERVED, **LABEL}
    )
    assert not is_qualification_evidence(forward(), raw)  # identifiant d'une autre spécification


def test_external_historical_and_simulated_results_are_never_qualification_evidence() -> None:
    external = spec()
    assert not is_qualification_evidence(external, decided(external, ("EXTERNAL_HISTORICAL",), **OBSERVED))
    simulated = executed(
        uuid4(), 0.001, decision="SUPPORTED", claim="TECHNICAL", data_origins=("SIMULATED",), metrics={}
    )
    assert not is_qualification_evidence(spec(experiment_id=simulated.experiment_id), simulated)
    experiment = forward()
    genuine = decided(experiment, **OBSERVED)
    for origins in (("EXTERNAL_HISTORICAL",), ("SIMULATED",), (XM, DataOrigin.SIMULATED)):
        mixed = genuine.model_copy(
            update={"data_origins": origins}
        )  # construit hors du contrat : la règle ne s'y fie pas
        assert not is_qualification_evidence(experiment, mixed), origins


@pytest.mark.parametrize(
    "metrics",
    [
        {},
        {"execution_prudence": "NOT_APPLICABLE"},
        {"execution_prudence": "NOT_APPLICABLE", "execution_costs": "DECLARED"},
        {"execution_prudence": "VERIFIED"},
        {"execution_prudence": "verified", "execution_costs": "PARTIALLY_DECLARED"},
        {"execution_prudence": None, "execution_costs": "MEASURED"},
        {"execution_prudence": "UNKNOWN", "execution_costs": "MEASURED"},
    ],
)
def test_a_prospective_result_without_justified_prudence_is_never_qualification_evidence(
    metrics: dict[str, Any],
) -> None:
    experiment = forward()
    assert not is_qualification_evidence(experiment, decided(experiment, **metrics))


# --- famille complète, sans sélection a posteriori --------------------------------------------------------------


def test_trials_without_p_value_count_as_p_equal_one() -> None:
    a, b, c = uuid4(), uuid4(), uuid4()
    family = correct_family(
        [FamilyMember(a, 0.01), FamilyMember(b, None), FamilyMember(c, 0.04)], correction="HOLM", alpha=0.05
    )
    assert family.family_size == 3
    assert family.raw[b] == 1.0
    assert math.isclose(family.adjusted[a], 0.03) and math.isclose(family.adjusted[c], 0.08)
    with pytest.raises(ValidationRuleError, match="vide"):
        correct_family([], correction="HOLM", alpha=0.05)
    with pytest.raises(ValidationRuleError, match="double"):
        correct_family([FamilyMember(a, 0.1), FamilyMember(a, 0.2)], correction="HOLM", alpha=0.05)


def test_the_first_standing_result_counts_never_a_better_rerun() -> None:
    a = uuid4()
    first = executed(a, 0.40)
    better = executed(a, 0.001, at=T0 + timedelta(hours=1))
    assert standing_result([better, first]) == first
    assert family_members([a], [first, better])[0].p_value == 0.40
    invalidation = executed(
        a,
        None,
        at=T0 + timedelta(hours=2),
        status="INVALIDATED",
        supersedes_result_id=first.result_id,
    )
    assert family_members([a], [first, better, invalidation])[0].p_value == 0.001  # seule une invalidation remplace


def test_every_registered_trial_is_a_member_whatever_its_fate() -> None:
    ran, gave_up, futile, never_ran = uuid4(), uuid4(), uuid4(), uuid4()
    results = [
        executed(ran, 0.02),
        abandoned(gave_up),
        executed(futile, 0.30, status="FUTILE", decision="NOT_SUPPORTED"),
    ]
    members = family_members([ran, gave_up, futile, never_ran], results)
    assert [m.p_value for m in members] == [0.02, None, None, None]
    with pytest.raises(ValidationRuleError, match="hors de la famille"):
        family_members([ran], results)


def test_abandoned_trials_can_turn_a_significant_effect_into_a_failure() -> None:
    experiment = spec(claim="TECHNICAL")  # alpha 0.1, Benjamini-Hochberg
    alone = decide(experiment, family=family_of(experiment, 0.03, []), sequential=None, market=None, bound=BOUND)
    assert alone.decision == "SUPPORTED"
    crowded = decide(
        experiment, family=family_of(experiment, 0.03, [None] * 4), sequential=None, market=None, bound=BOUND
    )
    assert (crowded.decision, crowded.family_size) == ("NOT_SUPPORTED", 5)
    assert crowded.adjusted_p_value is not None and math.isclose(crowded.adjusted_p_value, 0.15)


# --- chemins de la décision -------------------------------------------------------------------------------------


def test_descriptive_futile_and_short_samples_never_support() -> None:
    experiment = spec(claim="TECHNICAL")
    family = family_of(experiment, 0.001, [])
    descriptive = experiment.model_copy(update={"primary_test": None})
    assert decide(descriptive, family=None, sequential=None, market=None, bound=BOUND).decision == "INCONCLUSIVE"
    null = [(-1.0) ** i * (1.0 + 0.1 * (i % 3)) for i in range(200)]
    futile = run_sequential(
        null,
        min_sample=150,
        fractions=[0.5, 1.0],
        alpha=0.025,
        alternative="GREATER",
        futility=parse_futility_rule("conditional-power < 0.10 at 50% min_sample effect 0.05"),
    )
    stopped = decide(experiment, family=family, sequential=futile, market=None, bound=BOUND)
    assert (stopped.status, stopped.decision) == ("FUTILE", "NOT_SUPPORTED")
    assert stopped.metrics["futility_grammar_version"] == "1"
    short = decide(experiment, family=family, sequential=None, market=None, bound=BOUND, n_observations=149)
    assert (short.decision, short.reasons) == ("INCONCLUSIVE", ("échantillon préenregistré non atteint",))
    enough = decide(experiment, family=family, sequential=None, market=None, bound=BOUND, n_observations=150)
    assert enough.decision == "SUPPORTED"


def test_a_non_significant_effect_after_correction_is_not_supported() -> None:
    experiment = spec(claim="TECHNICAL")
    decision = decide(experiment, family=family_of(experiment, 0.09, [0.5]), sequential=None, market=None, bound=BOUND)
    assert (decision.decision, decision.p_value, decision.correction) == (
        "NOT_SUPPORTED",
        0.09,
        "BENJAMINI_HOCHBERG",
    )
    assert decision.adjusted_p_value is not None and math.isclose(decision.adjusted_p_value, 0.18)


def test_the_family_must_match_the_preregistered_test() -> None:
    experiment = spec(claim="TECHNICAL")
    other = correct_family([FamilyMember(experiment.experiment_id, 0.01)], correction="HOLM", alpha=0.1)
    with pytest.raises(ValidationRuleError, match="correction ou alpha"):
        decide(experiment, family=other, sequential=None, market=None, bound=BOUND)
    stranger = correct_family([FamilyMember(uuid4(), 0.01)], correction="BENJAMINI_HOCHBERG", alpha=0.1)
    with pytest.raises(ValidationRuleError, match="famille"):
        decide(experiment, family=stranger, sequential=None, market=None, bound=BOUND)


def test_a_market_claim_needs_every_condition() -> None:
    experiment = spec()  # claim MARKET, historique externe
    family = family_of(experiment, 0.001, [])
    missing = decide(experiment, family=family, sequential=None, market=None, bound=BOUND)
    assert (missing.decision, missing.reasons) == ("INCONCLUSIVE", ("preuves de marché absentes",))
    supported = decide(experiment, family=family, sequential=None, market=GOOD, bound=BOUND)
    assert (supported.decision, supported.reasons) == ("SUPPORTED", ())
    assert supported.metrics["research_conclusion_only"] is True
    assert supported.metrics["validation_config_sha256"] == BOUND.sha256


def _with(**changes: Any) -> MarketEvidence:
    values = {name: getattr(GOOD, name) for name in GOOD.__dataclass_fields__}
    return MarketEvidence(**{**values, **changes})


@pytest.mark.parametrize(
    ("evidence", "reason"),
    [
        (_with(execution_prudence="UNVERIFIED"), "prudence"),
        (_with(server_day_measured=False), "jour du serveur"),
        (_with(data_quality_resolved=False), "défaut de données"),
        (_with(stressed_means={"SPREAD_STRESS": 0.05, "COMBINED_STRESS": -0.01}), "COMBINED_STRESS négatif"),
        (_with(stressed_means={}), "aucun scénario de coûts majorés"),
        (_with(random_baseline_mean=None), "témoin aléatoire absent"),
        (_with(random_baseline_mean=0.10), "témoin aléatoire non battu"),
        (_with(random_baseline_mean=0.12), "témoin aléatoire non battu"),
        (_with(pbo=0.25), "PBO 0.250"),
        (_with(pbo=None), "PBO absente"),
        (_with(deflated_sharpe=None), "Sharpe dégonflé absent"),
        (_with(deflated_sharpe=0.90), "Sharpe dégonflé 0.900"),
        (_with(previously_exposed_windows=1), "déjà exposée"),
    ],
)
def test_each_missing_market_condition_is_named(evidence: MarketEvidence, reason: str) -> None:
    experiment = spec()
    decision = decide(
        experiment, family=family_of(experiment, 0.001, []), sequential=None, market=evidence, bound=BOUND
    )
    assert decision.decision == "INCONCLUSIVE"
    assert any(reason in item for item in decision.reasons), decision.reasons


def test_pbo_is_only_required_when_several_configurations_were_tried() -> None:
    assert market_refusals(spec(), _with(configurations_tested=1, pbo=None), BOUND) == ()
    assert market_refusals(spec(), _with(pbo=0.10), BOUND) == ()  # seuil inclus
    with pytest.raises(ValidationRuleError, match="configuration"):
        market_refusals(spec(), _with(configurations_tested=0), BOUND)


def test_simulated_data_never_support_a_market_claim() -> None:
    simulated = spec().model_copy(update={"data_origins": (DataOrigin.SIMULATED,)})  # refusée à l'enregistrement
    assert "données SIMULATED" in market_refusals(simulated, GOOD, BOUND)


# --- résultat de décision ----------------------------------------------------------------------------------------


def test_the_decision_result_cites_its_execution_and_stays_research_only() -> None:
    experiment = spec()
    base = executed(experiment.experiment_id, 0.001)
    decision = decide(experiment, family=family_of(experiment, 0.001, [0.4]), sequential=None, market=GOOD, bound=BOUND)
    recorded = decision_result(experiment, decision, base=base, result_id=uuid4(), completed_at=T0 + timedelta(1))
    assert (recorded.decision, recorded.family_size, recorded.correction) == ("SUPPORTED", 2, "BENJAMINI_HOCHBERG")
    assert recorded.metrics["decides_result_id"] == str(base.result_id)
    assert recorded.metrics["evidence_basis"] == "HISTORICAL"
    assert QUALIFICATION_NOTE in recorded.analysis
    assert not is_qualification_evidence(experiment, recorded)


def test_the_decision_result_refuses_a_foreign_or_unfinished_execution() -> None:
    experiment = spec()
    decision = decide(experiment, family=family_of(experiment, 0.001, []), sequential=None, market=GOOD, bound=BOUND)
    with pytest.raises(ValidationRuleError, match="même expérience"):
        decision_result(experiment, decision, base=executed(uuid4(), 0.001), result_id=uuid4(), completed_at=T0)
    with pytest.raises(ValidationRuleError, match="même expérience"):
        decision_result(
            experiment, decision, base=abandoned(experiment.experiment_id), result_id=uuid4(), completed_at=T0
        )
    with pytest.raises(ValidationRuleError, match="valeur p"):
        decision_result(
            experiment, decision, base=executed(experiment.experiment_id, 0.2), result_id=uuid4(), completed_at=T0
        )
