"""Une admission repose sur des preuves recevables, et le reste (ADR 0036, amendement 1).

Fonctions pures : l'appelant lit le registre et le journal **vérifié** (``status.verify_status_journal``), ce module
juge. Il ne lit aucune base et n'écrit rien.

- ``decision_refusals`` : raisons de refuser l'enregistrement d'une décision du propriétaire vers ``DEMO_ADMITTED`` ou
  ``OFFENSIVE_QUALIFIED``. Toute autre décision passe : suspendre ou retirer reste possible avec des preuves refusées.
- ``entry_block`` : raisons de bloquer les nouvelles entrées d'une version admise. Vide si ses preuves tiennent. Le
  blocage ne se lève pas seul : les résultats sont en ajout seul, et leur heure d'enregistrement est celle de la base.
- ``invalidated_results`` : ce que l'on montre au propriétaire avant sa signature.

**Résultat debout** : ni ``INVALIDATED``, ni cité par un résultat ``INVALIDATED`` ; un résultat de décision
(``decides_result_id``) tombe avec le résultat d'exécution qu'il juge. Si ce dernier est introuvable dans la même
expérience, ou est lui-même un résultat de décision, le résultat est **douteux** : il compte pour refuser, jamais pour
accepter. La recherche s'arrête à un pas.

Une valeur absente ou mal formée est un refus, jamais une erreur. Aucun motif ne contient de montant ni de prix.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Final
from uuid import UUID

from traderia.core.contracts import DataOrigin, ValidationStatus
from traderia.core.contracts.lab import ExperimentResult, ExperimentSpec, StrategySpec, StrategyStatusChange

from .candidacy import candidate_refusals
from .conclusions import has_evidence_prudence
from .gate2_record import COSTS_BASIS_KEY, gate2_refusals

DECIDES_KEY: Final = "decides_result_id"
ADMITTED_STATUSES: Final = frozenset({ValidationStatus.DEMO_ADMITTED, ValidationStatus.OFFENSIVE_QUALIFIED})
"""Statuts qui reposent sur des preuves, et que le blocage concerne."""
INVALIDATED_LINE: Final = "résultats invalidés : "
_ENDED: Final = frozenset({"COMPLETED", "FUTILE"})

_SIMULATED: Final = "données simulées"
_DECLARED: Final = "coûts déclarés, non mesurés"
_UNJUSTIFIED: Final = "coûts ou données non justifiés"


@dataclass(frozen=True, slots=True)
class RecordedResult:
    """Un résultat, l'heure de son enregistrement par la base, et les périodes que son exécution a exposées."""

    result: ExperimentResult
    recorded_at: datetime
    exposed: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True, slots=True)
class StatusEntry:
    """Une ligne vérifiée du journal des statuts et l'heure de son enregistrement par la base."""

    change: StrategyStatusChange
    recorded_at: datetime


@dataclass(frozen=True, slots=True)
class Evidence:
    """Ce que le registre contient sur les expériences citées."""

    strategy: StrategySpec
    experiments: Mapping[UUID, ExperimentSpec]
    results: tuple[RecordedResult, ...]

    def of(self, experiment_id: UUID) -> list[RecordedResult]:
        return [item for item in self.results if item.result.experiment_id == experiment_id]


@dataclass(frozen=True, slots=True)
class InvalidatedResult:
    """Un résultat écarté et le motif écrit par le laboratoire ; le motif n'est pas vérifié."""

    experiment_id: UUID
    result_id: UUID
    reason: str


def _is_decision(result: ExperimentResult) -> bool:
    return DECIDES_KEY in result.metrics


def _is_ended_run(result: ExperimentResult) -> bool:
    """Résultat d'une exécution menée à terme, jamais un résultat de décision."""
    return result.status in _ENDED and not _is_decision(result)


def _standing(results: Sequence[RecordedResult]) -> tuple[list[RecordedResult], list[RecordedResult]]:
    """(résultats debout, résultats douteux) d'une même expérience."""
    invalidated = {r.result.supersedes_result_id for r in results if r.result.status == "INVALIDATED"}
    kept = {
        str(r.result.result_id): r
        for r in results
        if r.result.status != "INVALIDATED" and r.result.result_id not in invalidated
    }
    known = {str(r.result.result_id): r.result for r in results}
    standing, doubtful = [], []
    for item in kept.values():
        if not _is_decision(item.result):
            standing.append(item)
            continue
        target = item.result.metrics[DECIDES_KEY]
        base = known.get(target) if isinstance(target, str) else None
        if base is None or _is_decision(base):
            doubtful.append(item)
        elif str(target) in kept:
            standing.append(item)
    return standing, doubtful


def _result_defects(result: ExperimentResult) -> list[str]:
    """Cas a, b et c lus dans un seul résultat."""
    defects = []
    if DataOrigin.SIMULATED in result.data_origins:
        defects.append(_SIMULATED)
    if COSTS_BASIS_KEY in result.metrics:
        defects.append(_DECLARED)
    if result.status in _ENDED and not has_evidence_prudence(result):
        defects.append(_UNJUSTIFIED)
    return defects


def _citation_refusals(experiment_id: UUID, evidence: Evidence) -> list[str]:
    """Cas a à e d'une expérience citée (§ 1)."""
    where = f"expérience {experiment_id}"
    spec = evidence.experiments.get(experiment_id)
    if spec is None:
        return [f"{where} : inconnue du registre"]
    standing, doubtful = _standing(evidence.of(experiment_id))
    found = {defect for item in (*standing, *doubtful) for defect in _result_defects(item.result)}
    if DataOrigin.SIMULATED in spec.data_origins:
        found.add(_SIMULATED)
    reasons: list[str] = [defect for defect in (_SIMULATED, _DECLARED, _UNJUSTIFIED) if defect in found]
    if not any(item.result.status == "COMPLETED" for item in standing):
        reasons.append("aucun résultat debout mené à terme")
    if (spec.strategy_id, spec.strategy_version) != (evidence.strategy.strategy_id, evidence.strategy.version):
        reasons.append("porte sur une autre stratégie ou une autre version")
    return [f"{where} : {reason}" for reason in reasons]


def _gate2_of(experiment_id: UUID, evidence: Evidence) -> list[str]:
    """Vide si **toutes** les exécutions debout et menées à terme de l'expérience tiennent la porte 2 (§ 2)."""
    standing, _ = _standing(evidence.of(experiment_id))
    runs = [item for item in standing if _is_ended_run(item.result)]
    if not runs:
        return [f"expérience {experiment_id} : porte 2 non satisfaite"]
    reasons = [reason for item in runs for reason in gate2_refusals(item.result, item.exposed)]
    return [f"expérience {experiment_id} : {reason}" for reason in dict.fromkeys(reasons)]


def _gate2_refusals(cited: Iterable[UUID], evidence: Evidence) -> list[str]:
    found = [_gate2_of(experiment_id, evidence) for experiment_id in cited]
    return [] if any(not reasons for reasons in found) else [reason for reasons in found for reason in reasons]


def _candidacy(journal: Sequence[StatusEntry]) -> StrategyStatusChange | str:
    """Dernière candidature non retirée du journal ; sinon le motif du refus (§ 3)."""
    found: StrategyStatusChange | None = None
    withdrawn = False
    for entry in journal:
        if entry.change.to_status is ValidationStatus.LAB_CANDIDATE:
            found, withdrawn = entry.change, False
        elif entry.change.to_status is ValidationStatus.DRAFT:
            withdrawn = found is not None
    if found is None:
        return "aucune candidature au journal de cette version"
    return "candidature retirée : une nouvelle candidature est nécessaire" if withdrawn else found


def _candidacy_refusals(candidacy: StrategyStatusChange, evidence: Evidence) -> list[str]:
    """Règles de candidature rejouées sur les seuls résultats debout."""
    cited = tuple(dict.fromkeys(candidacy.evidence_experiment_ids))
    standing = [item.result for experiment_id in cited for item in _standing(evidence.of(experiment_id))[0]]
    refusals = candidate_refusals(evidence.strategy, cited, evidence.experiments, standing)
    return [f"candidature : {refusal}" for refusal in refusals]


def invalidated_results(evidence: Evidence, experiment_ids: Iterable[UUID]) -> tuple[InvalidatedResult, ...]:
    """Résultats invalidés de ces expériences, une fois chacun, avec le motif de leur première invalidation."""
    found: dict[UUID, InvalidatedResult] = {}
    for experiment_id in dict.fromkeys(experiment_ids):
        for item in sorted(evidence.of(experiment_id), key=lambda r: r.recorded_at):
            target = item.result.supersedes_result_id
            if item.result.status == "INVALIDATED" and target is not None and target not in found:
                found[target] = InvalidatedResult(experiment_id, target, item.result.analysis)
    return tuple(found.values())


def _stated_count_refusals(reason: str, count: int) -> list[str]:
    """Le motif signé dit combien de résultats sont invalidés, sur une ligne à part ; le nombre est relu ici."""
    stated = {line for line in reason.split("\n") if line.startswith(INVALIDATED_LINE)}
    expected = f"{INVALIDATED_LINE}{count}"
    if stated == {expected} or (not stated and count == 0):
        return []
    return [f"le motif signé doit porter la ligne « {expected} »"]


def _admission_refusals(change: StrategyStatusChange, journal: Sequence[StatusEntry], evidence: Evidence) -> list[str]:
    """§ 1 à 3 pour une admission ; ``journal`` : les lignes qui la précèdent."""
    cited = tuple(dict.fromkeys(change.evidence_experiment_ids))
    refusals = _citations_refusals(cited, evidence)
    if cited:
        refusals += _gate2_refusals(cited, evidence)
    candidacy = _candidacy(journal)
    if isinstance(candidacy, str):
        return [*refusals, candidacy]
    refusals += _candidacy_refusals(candidacy, evidence)
    count = len(invalidated_results(evidence, (*cited, *candidacy.evidence_experiment_ids)))
    return refusals + _stated_count_refusals(change.reason, count)


def _citations_refusals(cited: Sequence[UUID], evidence: Evidence) -> list[str]:
    if not cited:
        return ["aucune expérience citée"]
    return [reason for experiment_id in cited for reason in _citation_refusals(experiment_id, evidence)]


def decision_refusals(
    change: StrategyStatusChange, journal: Sequence[StatusEntry], evidence: Evidence, *, recorded_at: datetime
) -> list[str]:
    """Raisons de refuser l'enregistrement de ``change``, décision signée et déjà vérifiée. ``journal`` : les lignes
    vérifiées de cette version, dans l'ordre. La signature du propriétaire ne lève aucun de ces refus."""
    if change.to_status is ValidationStatus.DEMO_ADMITTED:
        return _admission_refusals(change, journal, evidence)
    if change.to_status is ValidationStatus.OFFENSIVE_QUALIFIED:
        refusals = _citations_refusals(tuple(dict.fromkeys(change.evidence_experiment_ids)), evidence)
        if refusals:
            return refusals
        held = entry_block((*journal, StatusEntry(change, recorded_at)), evidence)
        return [f"admission en vigueur bloquée : {reason}" for reason in held]
    return []


def _later_defects(item: RecordedResult, gated: frozenset[UUID]) -> list[str]:
    """Ce qu'un résultat enregistré depuis l'admission retire à une preuve, même s'il est invalidé ensuite."""
    defects = _result_defects(item.result)
    if item.result.experiment_id in gated and _is_ended_run(item.result):
        defects += gate2_refusals(item.result, item.exposed)
    return defects


def entry_block(journal: Sequence[StatusEntry], evidence: Evidence) -> tuple[str, ...]:
    """Raisons de bloquer les entrées de la version dont voici le journal vérifié (§ 4) ; vide si l'admission tient, ou
    s'il n'y a pas d'admission en vigueur : le statut seul interdit alors les entrées."""
    if not journal or journal[-1].change.to_status not in ADMITTED_STATUSES:
        return ()
    index = max(i for i, entry in enumerate(journal) if entry.change.to_status is ValidationStatus.DEMO_ADMITTED)
    admission, before = journal[index], journal[:index]
    reasons = _admission_refusals(admission.change, before, evidence)
    candidacy = _candidacy(before)
    proofs = list(admission.change.evidence_experiment_ids)
    if not isinstance(candidacy, str):
        proofs += candidacy.evidence_experiment_ids
    for entry in journal[index + 1 :]:
        proofs += entry.change.evidence_experiment_ids
        reasons += _citations_refusals(tuple(dict.fromkeys(entry.change.evidence_experiment_ids)), evidence)

    since = admission.recorded_at
    earlier = Evidence(
        evidence.strategy, evidence.experiments, tuple(r for r in evidence.results if r.recorded_at < since)
    )
    gated = frozenset(i for i in admission.change.evidence_experiment_ids if not _gate2_of(i, earlier))
    for experiment_id in dict.fromkeys(proofs):
        for item in evidence.of(experiment_id):
            if item.recorded_at < since:
                continue
            where = f"expérience {experiment_id} : résultat"
            if item.result.status == "INVALIDATED":
                reasons.append(f"{where} {item.result.supersedes_result_id} invalidé depuis l'admission")
                continue
            defects = _later_defects(item, gated)
            reasons += [f"{where} {item.result.result_id} : {defect}" for defect in defects]
    return tuple(dict.fromkeys(reasons))


__all__ = [
    "ADMITTED_STATUSES",
    "INVALIDATED_LINE",
    "Evidence",
    "InvalidatedResult",
    "RecordedResult",
    "StatusEntry",
    "decision_refusals",
    "entry_block",
    "invalidated_results",
]
