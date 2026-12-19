"""Décision statistique d'une expérience (jalon 2.4, incrément 5).

Seul le test principal préenregistré conclut, avec la correction de sa famille et les seuils en vigueur à
l'enregistrement. Règles :

- **Famille complète** : tous les essais enregistrés de la famille comptent dans la correction ; un essai sans valeur
  p (abandonné, interrompu, futile, pas encore exécuté) compte avec ``p = 1`` : jamais retiré après coup.
- **Aucune sélection a posteriori** : pour chaque essai, seul compte son **premier** résultat non invalidé ; un
  nouveau passage ne remplace un résultat que par une invalidation consignée (``INVALIDATED``), jamais parce qu'il est
  meilleur.
- **Échantillon** : sous ``min_sample`` observations, la décision est ``INCONCLUSIVE``.
- **Futilité** : l'expérience arrêtée par sa règle est ``FUTILE`` et ``NOT_SUPPORTED``.
- **Conclusion ``MARKET``** soutenue seulement si toutes les conditions tiennent ; sinon ``INCONCLUSIVE`` avec ses
  raisons (l'effet peut être significatif, la preuve reste insuffisante) : prudence d'exécution jamais
  ``UNVERIFIED`` (règle de la 2.3 ; la prudence justifiée d'une preuve se juge à sa citation,
  ``has_evidence_prudence``) ; aucune donnée ``SIMULATED`` ; scénarios de coûts majorés non négatifs ; témoin aléatoire
  battu d'au moins l'écart préenregistré ; PBO sous le seuil quand plusieurs configurations ont été essayées ; Sharpe
  dégonflé au-dessus du seuil ; aucune lecture hors échantillon d'une période déjà exposée.
- **Recherche et qualification** (ADR 0034 § 4, ADR 0009) : ``evidence_basis`` vaut ``HISTORICAL``, ``SIMULATED`` ou
  ``PROSPECTIVE_XM``. Un résultat ``HISTORICAL``, même ``SUPPORTED``, est une **conclusion de recherche** : il ne
  satisfait jamais la porte statistique du mandat, qui exige des mesures prospectives XM. Aucune décision du
  laboratoire n'autorise un trading ni ne rend une stratégie opérationnelle : la porte appartient au contrôle et au
  propriétaire.
- **Version 2 des seuils** (N13-bis) : une spécification hors du protocole (``protocol_refusals``) n'est pas jugée ;
  le témoin se juge sur sa distribution de graines (``witness_test``), et l'écart ponctuel au témoin de la seule
  graine de l'expérience ne décide plus. La version 1 garde ses règles.
- **Critères de rejet R1 à R7 en version 2** (``rejection.py``), pour une affirmation ``MARKET`` d'exploration, après
  le test principal corrigé : un critère qui rejette donne ``NOT_SUPPORTED`` ; un rapport absent, ``INCONCLUSIVE`` ;
  une stratégie hors des familles du protocole (``trend-breakout``, ``mean-reversion``), ``INCONCLUSIVE`` (aucun
  critère préenregistré). Une confirmation reste ``INCONCLUSIVE`` tant que le verdict de la séance scellée (R8) ne
  lui est pas donné. Les huit critères sont consignés dans les métriques (``rejection_criteria``).
- **Confirmation en version 2** (``sealed``) : le verdict de la séance du segment scellé (``confirm_sealed_session``)
  remplace la correction de la famille d'exploration : sa valeur p, sa valeur p de Holm, la taille de la séance et R8.
  Verrou de R7 (texte du propriétaire du 2026-12-17 à 23:51 ; ADR 0047 § 5) : sans la forme admise du témoin
  (``witness_form``), la confirmation reste ``INCONCLUSIVE`` (``R7_UNSTRUCTURED``) : le verdict est consigné
  (``sealed_verdict``), jamais présenté comme une décision. La forme admise (``random_witness``) est celle d'une
  finaliste dont R7 a été jugé, en exploration, sur le champ structuré (``run_sealed_session`` la vérifie avant toute
  lecture). Avec elle, la décision suit le verdict : ``NOT_SUPPORTED`` (R8 ou Holm) et ``INCONCLUSIVE`` (segment trop
  court) tels quels ; un verdict ``SUPPORTED`` passe encore par les refus de marché, et sans preuves de marché la
  décision reste ``INCONCLUSIVE`` (« preuves de marché absentes »).
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Final, Literal
from uuid import UUID

from pydantic import JsonValue

from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import ExperimentResult, ExperimentSpec
from traderia.lab.registry.conclusions import has_evidence_prudence
from traderia.lab.registry.server_day import registered_server_day, result_server_day

from .config import BoundThresholds
from .confirmation import SealedVerdict
from .declaration import WitnessForm, read_witness_declaration
from .errors import ValidationRuleError
from .protocol import protocol_refusals, witness_test
from .rejection import REJECTION_FAMILIES, RejectionReport
from .sequential import SequentialOutcome
from .statistics import correct

EvidenceBasis = Literal["HISTORICAL", "SIMULATED", "PROSPECTIVE_XM"]
ExecutionPrudence = Literal["VERIFIED", "UNVERIFIED", "NOT_APPLICABLE"]
QUALIFICATION_NOTE: Final = (
    "Conclusion de recherche : jamais une qualification prospective, jamais une autorisation de trading "
    "(ADR 0034 § 4, ADR 0009)."
)
STRESS_SCENARIOS: Final = ("SPREAD_STRESS", "COST_MARKUP", "COMBINED_STRESS")
REJECTION_ABSENT: Final = "critères de rejet R1 à R7 absents"
SEALED_VERDICT_ABSENT: Final = "R8 : verdict de la séance scellée absent"
MARKET_EVIDENCE_ABSENT: Final = "preuves de marché absentes"
R7_UNSTRUCTURED: Final = "R7 : déclaration du témoin non structurée"
_REJECTION_PURPOSES: Final = ("EXPLORATORY", "CONFIRMATORY")
_UNRUN_P: Final = 1.0


def evidence_basis(spec: ExperimentSpec) -> EvidenceBasis:
    if spec.purpose == "PROSPECTIVE" and set(spec.data_origins) == {DataOrigin.XM_DEMO}:
        return "PROSPECTIVE_XM"
    if DataOrigin.SIMULATED in spec.data_origins:
        return "SIMULATED"
    return "HISTORICAL"


def is_qualification_evidence(spec: ExperimentSpec, result: ExperimentResult) -> bool:
    """Vrai seulement pour le résultat ``SUPPORTED`` mené à terme d'une expérience **prospective sur données XM**,
    de provenance XM seule et de prudence d'exécution justifiée (``has_evidence_prudence``).

    La base de preuve se recalcule depuis la spécification enregistrée (``evidence_basis(spec)`` : objectif
    ``PROSPECTIVE``, suivi ``STRATEGY_FORWARD`` sur des données toutes postérieures à l'enregistrement, par contrat) ;
    l'étiquette ``evidence_basis`` écrite dans le résultat doit concorder, mais ne suffit jamais : un résultat
    historique XM, ou d'une autre expérience, qui porte l'étiquette ``PROSPECTIVE_XM`` reste faux. Tout résultat
    historique ou simulé est faux. Même vrai, ce n'est qu'une pièce soumise à la porte statistique du contrôle,
    jamais une décision du laboratoire ni une autorisation de trading (ADR 0009)."""
    return (
        result.experiment_id == spec.experiment_id
        and evidence_basis(spec) == "PROSPECTIVE_XM"
        and result.status == "COMPLETED"
        and result.decision == "SUPPORTED"
        and result.metrics.get("evidence_basis") == "PROSPECTIVE_XM"
        and result.metrics.get("research_conclusion_only") is False
        and set(result.data_origins) == {DataOrigin.XM_DEMO}
        and has_evidence_prudence(result)
    )


@dataclass(frozen=True, slots=True)
class FamilyMember:
    """Un essai enregistré de la famille, la valeur p brute de son test principal et le jour du serveur de son résultat
    (``None`` si aucun). Des essais de jours différents comptent tous dans la correction : changer de jour est un essai
    de plus, jamais une façon d'en retirer un."""

    experiment_id: UUID
    p_value: float | None
    server_day: str | None = None


def standing_results(results: Sequence[ExperimentResult]) -> list[ExperimentResult]:
    """Résultats non invalidés."""
    invalidated = {r.supersedes_result_id for r in results if r.status == "INVALIDATED"}
    return [r for r in results if r.status != "INVALIDATED" and r.result_id not in invalidated]


def standing_result(results: Sequence[ExperimentResult]) -> ExperimentResult | None:
    """Premier résultat non invalidé d'un essai (ordre de ``completed_at``, puis ``result_id``) ; aucun si absent."""
    standing = standing_results(results)
    return min(standing, key=lambda r: (r.completed_at, r.result_id)) if standing else None


def family_members(experiment_ids: Sequence[UUID], results: Sequence[ExperimentResult]) -> tuple[FamilyMember, ...]:
    """Un membre par essai **enregistré** de la famille (``PgLabRegistry.family_experiments``), avec la valeur p de
    son premier résultat non invalidé ; un essai sans résultat, abandonné, interrompu ou futile compte sans valeur p.
    Les résultats d'un même essai portent tous le même jour du serveur, celui de son préenregistrement."""
    by_experiment: dict[UUID, list[ExperimentResult]] = {}
    for result in results:
        by_experiment.setdefault(result.experiment_id, []).append(result)
    unknown = set(by_experiment) - set(experiment_ids)
    if unknown:
        raise ValidationRuleError("résultat d'un essai hors de la famille enregistrée")
    members = []
    for experiment_id in experiment_ids:
        own = by_experiment.get(experiment_id, [])
        if len({result_server_day(r) for r in standing_results(own)}) > 1:
            raise ValidationRuleError(f"essai {experiment_id} : résultats de jours du serveur différents")
        found = standing_result(own)
        usable = found is not None and found.status == "COMPLETED"
        p_value = found.p_value if usable and found is not None else None
        members.append(FamilyMember(experiment_id, p_value, None if found is None else result_server_day(found)))
    return tuple(members)


@dataclass(frozen=True, slots=True)
class FamilyCorrection:
    correction: Literal["HOLM", "BENJAMINI_HOCHBERG"]
    alpha: float
    family_size: int
    raw: Mapping[UUID, float]
    adjusted: Mapping[UUID, float]


def correct_family(
    members: Sequence[FamilyMember], *, correction: Literal["HOLM", "BENJAMINI_HOCHBERG"], alpha: float
) -> FamilyCorrection:
    """Correction sur **toute** la famille enregistrée : un essai sans valeur p compte avec ``p = 1``."""
    if not members:
        raise ValidationRuleError("famille vide")
    ids = [member.experiment_id for member in members]
    if len(set(ids)) != len(ids):
        raise ValidationRuleError("essai en double dans la famille")
    raw = [_UNRUN_P if member.p_value is None else member.p_value for member in members]
    adjusted = correct(raw, correction, alpha)
    return FamilyCorrection(
        correction=correction,
        alpha=alpha,
        family_size=len(members),
        raw=dict(zip(ids, raw, strict=True)),
        adjusted=dict(zip(ids, adjusted.adjusted, strict=True)),
    )


@dataclass(frozen=True, slots=True)
class MarketEvidence:
    """Ce qu'une conclusion ``MARKET`` exige en plus du test principal."""

    execution_prudence: ExecutionPrudence
    server_day_measured: bool  # faux : historique XM dont le jour du serveur n'est pas mesuré
    data_quality_resolved: bool  # faux : un défaut de données que rien n'explique (``open_defects``)
    stressed_means: Mapping[str, float]  # scénario de coûts majorés -> moyenne de l'indicateur principal
    strategy_mean: float
    random_baseline_mean: float | None  # même fenêtre, mêmes coûts, graine de l'expérience
    configurations_tested: int
    pbo: float | None
    deflated_sharpe: float | None
    previously_exposed_windows: int = 0
    witness_means: tuple[float, ...] | None = None  # version 2 : un R moyen par graine de témoin, mêmes fenêtres


def _cost_refusals(spec: ExperimentSpec, evidence: MarketEvidence) -> list[str]:
    reasons: list[str] = []
    if evidence.execution_prudence == "UNVERIFIED":
        reasons.append("prudence des coûts d'exécution non vérifiée par une mesure XM")
    if not evidence.server_day_measured:
        reasons.append("historique XM dont le jour du serveur n'est pas mesuré")
    if not evidence.data_quality_resolved:
        reasons.append("défaut de données ouvert dans le rapport de qualité")
    if DataOrigin.SIMULATED in spec.data_origins:
        reasons.append("données SIMULATED")
    if not any(name in evidence.stressed_means for name in STRESS_SCENARIOS):
        reasons.append("aucun scénario de coûts majorés")
    reasons.extend(
        f"scénario {name} négatif ({value:.4f})"
        for name, value in sorted(evidence.stressed_means.items())
        if value < 0.0
    )
    return reasons


def _witness_refusals(evidence: MarketEvidence, bound: BoundThresholds) -> list[str]:
    """Version 2 : distribution des témoins ; version 1 : écart ponctuel au témoin de la graine de l'expérience."""
    baseline = bound.thresholds.random_baseline
    if baseline.distribution:
        if evidence.witness_means is None:
            return ["témoin aléatoire absent"]
        outcome = witness_test(evidence.strategy_mean, evidence.witness_means, bound=bound)
        if outcome.beaten:
            return []
        return [f"témoin aléatoire non dépassé : p_témoin {outcome.p_value:.3f} au-dessus de {outcome.p_max}"]
    if evidence.random_baseline_mean is None:
        return ["témoin aléatoire absent"]
    lead = evidence.strategy_mean - evidence.random_baseline_mean
    if lead <= 0.0 or lead < float(baseline.min_margin or 0):
        return ["témoin aléatoire non battu de l'écart préenregistré"]
    return []


def _selection_refusals(evidence: MarketEvidence, bound: BoundThresholds) -> list[str]:
    thresholds = bound.thresholds
    reasons = _witness_refusals(evidence, bound)
    if evidence.configurations_tested < 1:
        raise ValidationRuleError("au moins une configuration essayée")
    pbo_max = float(thresholds.overfitting.pbo_max)
    if evidence.configurations_tested > 1 and evidence.pbo is None:
        reasons.append("PBO absente alors que plusieurs configurations ont été essayées")
    elif evidence.configurations_tested > 1 and evidence.pbo is not None and evidence.pbo > pbo_max:
        reasons.append(f"PBO {evidence.pbo:.3f} au-dessus du seuil préenregistré")
    if evidence.deflated_sharpe is None:
        reasons.append("Sharpe dégonflé absent")
    elif evidence.deflated_sharpe < float(thresholds.overfitting.dsr_min):
        reasons.append(f"Sharpe dégonflé {evidence.deflated_sharpe:.3f} sous le seuil préenregistré")
    if evidence.previously_exposed_windows:
        reasons.append("période hors échantillon déjà exposée à une autre expérience de la famille")
    return reasons


def _criteria_metrics(report: RejectionReport) -> list[JsonValue]:
    return [
        {
            "code": c.code,
            "applies": c.applies,
            "rejected": c.rejected,
            "value": c.value if c.value is not None and math.isfinite(c.value) else None,
            "threshold": c.threshold,
            "reason": c.reason,
        }
        for c in report.criteria
    ]


def _criteria_refusals(
    spec: ExperimentSpec, rejection: RejectionReport | None, bound: BoundThresholds, metrics: dict[str, JsonValue]
) -> tuple[bool, tuple[str, ...]]:
    """Critères de rejet de la version 2 : (rejet, raisons). Hors de leur portée, rien."""
    if bound.thresholds.rejection is None or spec.claim != "MARKET" or spec.purpose not in _REJECTION_PURPOSES:
        return False, ()
    if spec.purpose == "CONFIRMATORY":
        return False, (SEALED_VERDICT_ABSENT,)
    if spec.strategy_id not in REJECTION_FAMILIES:
        return False, (f"aucun critère de rejet préenregistré pour la stratégie {spec.strategy_id}",)
    if rejection is None:
        return False, (REJECTION_ABSENT,)
    if rejection.family != spec.strategy_id:
        raise ValidationRuleError(
            f"critères R1 à R8 de la famille {rejection.family}, pour la stratégie {spec.strategy_id}"
        )
    metrics["rejection_criteria"] = _criteria_metrics(rejection)
    metrics["witness_declaration"] = read_witness_declaration(spec).form  # ADR 0047 : forme sur laquelle R7 est jugé
    return (True, rejection.reasons) if rejection.rejected else (False, ())


def market_refusals(spec: ExperimentSpec, evidence: MarketEvidence, bound: BoundThresholds) -> tuple[str, ...]:
    """Raisons qui interdisent une conclusion ``MARKET`` soutenue ; vide si toutes les conditions tiennent."""
    return (*_cost_refusals(spec, evidence), *_selection_refusals(evidence, bound))


@dataclass(frozen=True, slots=True)
class Decision:
    status: Literal["COMPLETED", "FUTILE"]
    decision: Literal["SUPPORTED", "NOT_SUPPORTED", "INCONCLUSIVE"]
    p_value: float | None
    adjusted_p_value: float | None
    correction: Literal["HOLM", "BENJAMINI_HOCHBERG", "NONE"]
    family_size: int | None
    evidence_basis: EvidenceBasis
    reasons: tuple[str, ...]
    metrics: dict[str, JsonValue] = field(default_factory=dict)


def decide(
    spec: ExperimentSpec,
    *,
    family: FamilyCorrection | None,
    sequential: SequentialOutcome | None,
    market: MarketEvidence | None,
    bound: BoundThresholds,
    n_observations: int | None = None,
    rejection: RejectionReport | None = None,
    sealed: SealedVerdict | None = None,
    witness_form: WitnessForm | None = None,
) -> Decision:
    """Décision du test principal. ``family`` porte la valeur p brute de l'expérience (séquentielle si regards) et sa
    valeur ajustée sur toute la famille ; ``n_observations`` : taille de l'échantillon testé (sans regards) ;
    ``rejection`` : critères R1 à R7 de la version 2, calculés sur les mêmes trades que le test principal ;
    ``sealed`` : verdict de la séance du segment scellé, pour une confirmation ``MARKET`` en version 2 ;
    ``witness_form`` : avec ``sealed`` seulement, la forme sur laquelle R7 a été jugé à l'exploration de la finaliste
    (ADR 0047 § 5) ; sans ``random_witness``, la confirmation reste ``INCONCLUSIVE`` (``R7_UNSTRUCTURED``)."""
    _check_arguments(spec, rejection, sealed, bound, witness_form)
    basis = evidence_basis(spec)
    metrics = _base_metrics(basis, sequential, bound)
    test = spec.primary_test
    if test is None:
        return _decision("COMPLETED", "INCONCLUSIVE", basis, ("étude descriptive : aucun test principal",), metrics)
    refusals = protocol_refusals(spec, bound)
    if refusals:
        joined = " ; ".join(refusals)
        raise ValidationRuleError(f"spécification hors du protocole de la version {bound.version} : {joined}")
    early = _before_the_test(
        spec,
        sequential=sequential,
        sealed=sealed,
        market=market,
        witness_form=witness_form,
        n_observations=n_observations,
        bound=bound,
        basis=basis,
        metrics=metrics,
    )
    if early is not None:
        return early
    if family is None or spec.experiment_id not in family.adjusted:
        raise ValidationRuleError("l'expérience n'appartient pas à la famille corrigée")
    if family.correction != test.correction or family.alpha != test.alpha:
        raise ValidationRuleError("correction ou alpha différents du test principal préenregistré")
    raw, adjusted = family.raw[spec.experiment_id], family.adjusted[spec.experiment_id]

    def tested(decision: Literal["SUPPORTED", "NOT_SUPPORTED", "INCONCLUSIVE"], reasons: tuple[str, ...]) -> Decision:
        return _decision(
            "COMPLETED",
            decision,
            basis,
            reasons,
            metrics,
            p_value=raw,
            adjusted_p_value=adjusted,
            correction=family.correction,
            family_size=family.family_size,
        )

    if adjusted > test.alpha:
        return tested("NOT_SUPPORTED", ("test principal non significatif après correction",))
    rejected, reasons = _criteria_refusals(spec, rejection, bound, metrics)
    if rejected:
        return tested("NOT_SUPPORTED", reasons)
    if spec.claim == "MARKET":
        reasons += (MARKET_EVIDENCE_ABSENT,) if market is None else market_refusals(spec, market, bound)
        if market is not None and market.witness_means is not None and bound.thresholds.random_baseline.distribution:
            witness = witness_test(market.strategy_mean, market.witness_means, bound=bound)
            metrics["witness_p_value"] = witness.p_value
            metrics["witness_seeds"] = witness.count
            metrics["witness_at_least"] = witness.at_least
    return tested("INCONCLUSIVE", reasons) if reasons else tested("SUPPORTED", ())


def _check_arguments(
    spec: ExperimentSpec,
    rejection: RejectionReport | None,
    sealed: SealedVerdict | None,
    bound: BoundThresholds,
    witness_form: WitnessForm | None,
) -> None:
    if rejection is not None and bound.thresholds.rejection is None:
        raise ValidationRuleError(f"critères R1 à R8 : version 2 des seuils (version {bound.version})")
    if witness_form is not None and sealed is None:
        raise ValidationRuleError("forme du témoin admise : avec un verdict de la séance scellée seulement")
    if sealed is not None:
        _check_sealed(spec, sealed, bound)


def _base_metrics(
    basis: EvidenceBasis, sequential: SequentialOutcome | None, bound: BoundThresholds
) -> dict[str, JsonValue]:
    metrics: dict[str, JsonValue] = {
        "evidence_basis": basis,
        "research_conclusion_only": basis != "PROSPECTIVE_XM",
        "qualification_note": QUALIFICATION_NOTE,
        "validation_config_version": bound.version,
        "validation_config_sha256": bound.sha256,
    }
    if sequential is not None:
        metrics["futility_grammar_version"] = sequential.futility_grammar_version
        metrics["sequential_looks"] = [
            {"n": look.n, "z": look.z, "z_boundary": look.z_boundary, "conditional_power": look.conditional_power}
            for look in sequential.looks
        ]
        metrics["obrien_fleming_boundary"] = sequential.plan.boundary
    return metrics


def _before_the_test(
    spec: ExperimentSpec,
    *,
    sequential: SequentialOutcome | None,
    sealed: SealedVerdict | None,
    market: MarketEvidence | None,
    witness_form: WitnessForm | None,
    n_observations: int | None,
    bound: BoundThresholds,
    basis: EvidenceBasis,
    metrics: dict[str, JsonValue],
) -> Decision | None:
    """Futilité, verdict de la séance scellée, échantillon trop court : décidés sans la correction de famille."""
    if sequential is not None and sequential.reason == "FUTILITY":
        return _decision("FUTILE", "NOT_SUPPORTED", basis, ("règle de futilité franchie",), metrics)
    if sealed is not None:
        return _sealed_decision(spec, sealed, bound, basis, metrics, market=market, witness_form=witness_form)
    short = n_observations is not None and n_observations < spec.min_sample
    if (sequential is not None and not sequential.complete) or short:
        return _decision("COMPLETED", "INCONCLUSIVE", basis, ("échantillon préenregistré non atteint",), metrics)
    return None


def _check_sealed(spec: ExperimentSpec, sealed: SealedVerdict, bound: BoundThresholds) -> None:
    if bound.thresholds.sealed_segment is None:
        raise ValidationRuleError(f"verdict de la séance scellée : version 2 des seuils (version {bound.version})")
    if spec.purpose != "CONFIRMATORY":
        raise ValidationRuleError("verdict de la séance scellée : une confirmation seulement")
    if spec.claim != "MARKET":
        raise ValidationRuleError("verdict de la séance scellée : affirmation MARKET seulement")
    if sealed.experiment_id != spec.experiment_id:
        raise ValidationRuleError("verdict de la séance scellée d'une autre expérience")


def _sealed_decision(
    spec: ExperimentSpec,
    sealed: SealedVerdict,
    bound: BoundThresholds,
    basis: EvidenceBasis,
    metrics: dict[str, JsonValue],
    *,
    market: MarketEvidence | None,
    witness_form: WitnessForm | None,
) -> Decision:
    """Le verdict est consigné. Sans la forme admise, la décision attend (``R7_UNSTRUCTURED``) ; avec elle, elle suit
    le verdict, et un verdict ``SUPPORTED`` passe encore par les refus de marché (ADR 0047 § 5)."""
    segment = bound.thresholds.sealed_segment
    min_trades = 0 if segment is None else segment.min_trades
    lifted = witness_form == "random_witness"
    recorded: dict[str, JsonValue] = {
        "decision": sealed.decision,
        "reasons": list(sealed.reasons),
        "n": sealed.n,
        "mean": sealed.mean,
        "p_value": sealed.p_value,
        "adjusted_p_value": sealed.adjusted_p_value,
        "correction": sealed.correction,
        "family_size": sealed.family_size,
        "r8_rejected": sealed.n >= min_trades and sealed.mean is not None and sealed.mean <= 0.0,
    }
    if not lifted:
        recorded["withheld"] = R7_UNSTRUCTURED
    metrics["sealed_verdict"] = recorded
    if lifted:
        metrics["witness_declaration"] = witness_form

    def judged(decision: Literal["SUPPORTED", "NOT_SUPPORTED", "INCONCLUSIVE"], reasons: tuple[str, ...]) -> Decision:
        return _decision(
            "COMPLETED",
            decision,
            basis,
            reasons,
            metrics,
            p_value=sealed.p_value,
            adjusted_p_value=sealed.adjusted_p_value,
            correction=sealed.correction,
            family_size=sealed.family_size,
        )

    if not lifted:
        return judged("INCONCLUSIVE", (*sealed.reasons, R7_UNSTRUCTURED))
    if sealed.decision != "SUPPORTED":
        return judged(sealed.decision, sealed.reasons)
    refusals = (MARKET_EVIDENCE_ABSENT,) if market is None else market_refusals(spec, market, bound)
    return judged("INCONCLUSIVE", refusals) if refusals else judged("SUPPORTED", ())


def _decision(
    status: Literal["COMPLETED", "FUTILE"],
    decision: Literal["SUPPORTED", "NOT_SUPPORTED", "INCONCLUSIVE"],
    basis: EvidenceBasis,
    reasons: tuple[str, ...],
    metrics: dict[str, JsonValue],
    *,
    p_value: float | None = None,
    adjusted_p_value: float | None = None,
    correction: Literal["HOLM", "BENJAMINI_HOCHBERG", "NONE"] = "NONE",
    family_size: int | None = None,
) -> Decision:
    return Decision(
        status=status,
        decision=decision,
        p_value=p_value,
        adjusted_p_value=adjusted_p_value,
        correction=correction,
        family_size=family_size,
        evidence_basis=basis,
        reasons=reasons,
        metrics={**metrics, "decision_reasons": list(reasons)},
    )


def decision_result(
    spec: ExperimentSpec, decision: Decision, *, base: ExperimentResult, result_id: UUID, completed_at: datetime
) -> ExperimentResult:
    """Résultat de décision, consigné après le résultat d'exécution ``base`` qu'il cite (``decides_result_id``) ; il
    reprend ses observations et ses scénarios de coûts, jamais l'ouverture d'un segment scellé (déjà consignée).

    Le registre lie chaque résultat mené à terme à **une** exécution qui lui est propre (``lab.results.run_id``
    unique) : la décision se consigne avec sa propre exécution (``ResearchRun`` de décision, même expérience), jamais
    avec celle du résultat d'exécution."""
    if base.experiment_id != spec.experiment_id or base.status != "COMPLETED":
        raise ValidationRuleError("la décision porte sur un résultat d'exécution mené à terme de la même expérience")
    if result_server_day(base) != registered_server_day(spec.cost_assumptions):
        raise ValidationRuleError("jour du serveur du résultat différent de celui du préenregistrement")
    if decision.p_value is not None and base.p_value is not None and decision.p_value != base.p_value:
        raise ValidationRuleError("valeur p de la décision différente de celle du résultat d'exécution")
    return ExperimentResult(
        result_id=result_id,
        experiment_id=spec.experiment_id,
        completed_at=completed_at,
        status=decision.status,
        decision=decision.decision,
        claim=spec.claim,
        n_observations=base.n_observations,
        n_unit=base.n_unit,
        metrics={**base.metrics, **decision.metrics, "decides_result_id": str(base.result_id)},
        estimate=base.estimate,
        cost_scenarios=base.cost_scenarios,
        p_value=decision.p_value,
        adjusted_p_value=decision.adjusted_p_value,
        correction=decision.correction,
        family_size=decision.family_size,
        data_origins=base.data_origins,
        reproducibility=base.reproducibility,
        analysis=_decision_analysis(decision),
        artifacts=base.artifacts,
    )


def _decision_analysis(decision: Decision) -> str:
    reasons = " ; ".join(decision.reasons) if decision.reasons else "toutes les conditions préenregistrées tiennent"
    text = f"Décision {decision.decision} ({decision.evidence_basis}) : {reasons}. "
    if decision.evidence_basis != "PROSPECTIVE_XM":
        text += QUALIFICATION_NOTE
    return text[:4000]
