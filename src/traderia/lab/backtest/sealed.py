"""Séance du segment final scellé, version 2 des seuils (N13-bis, incrément B du branchement).

Ordre imposé :

1. **Admission, avant toute lecture** : chaque finaliste cite sa spécification d'exploration et le résultat de
   décision de cette exploration, qui doit être ``SUPPORTED`` (Q3), pour une affirmation ``MARKET`` et la même
   stratégie (identifiant et version), avec R7 jugé sur la forme structurée du témoin (ADR 0047 § 5 : la forme
   consignée ``witness_declaration`` et la relecture de la spécification d'exploration donnent toutes deux
   ``random_witness``) ; une seule finaliste par famille (``strategy_id``) ; toutes les demandes passent
   ``check_request`` ; la séance a une seule graine, préenregistrée par chaque finaliste (``ExperimentSpec.seed``),
   pour que la valeur p de la décision soit celle du résultat d'exécution qu'elle cite.
2. **Une lecture ``CONFIRMATION`` par finaliste**, sous un même lot d'exposition (``DataExposure.batch_id``) attribué
   ici seulement : les finalistes d'une séance s'ouvrent ensemble ; une seconde séance sur le même segment est refusée
   par le registre (``check_exposure``).
3. **Jugement de la séance** (``confirm_sealed_session`` : Holm sur les finalistes, 30 trades au moins, R8), puis une
   décision par finaliste (``decide(..., sealed=verdict, witness_form=...)``), qui suit le verdict.

Aucune preuve de marché n'est encore définie pour le segment scellé : un verdict ``SUPPORTED`` donne donc
``INCONCLUSIVE`` (« preuves de marché absentes »), jamais ``SUPPORTED``. Consigner ces décisions
(``decision_result``, avec leur propre exécution) appartient à l'appelant.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from traderia.core.contracts.lab import ExperimentResult, ExperimentSpec
from traderia.core.ids import uuid7
from traderia.core.ports import Clock
from traderia.lab.data import DatasetCatalog
from traderia.lab.validation import (
    BoundThresholds,
    Decision,
    SealedReading,
    SealedVerdict,
    ValidationRuleError,
    WitnessForm,
    confirm_sealed_session,
    decide,
    read_witness_declaration,
)

from .metrics import r_values
from .runner import (
    BacktestReport,
    BacktestRequest,
    ExperimentRecorder,
    PreparedRun,
    abort_prepared,
    check_request,
    prepare_backtest,
    run_prepared,
)


@dataclass(frozen=True, slots=True)
class Finalist:
    """Une finaliste : sa demande de confirmation et la décision d'exploration qui l'admet."""

    request: BacktestRequest
    exploration_spec: ExperimentSpec
    exploration: ExperimentResult


@dataclass(frozen=True, slots=True)
class SealedSession:
    batch_id: UUID
    reports: tuple[BacktestReport, ...]
    verdicts: tuple[SealedVerdict, ...]
    decisions: tuple[Decision, ...]


def _admit(finalist: Finalist) -> WitnessForm:
    request, explored, result = finalist.request, finalist.exploration_spec, finalist.exploration
    spec = request.spec
    name = f"finaliste {spec.strategy_id}"
    if request.phase != "CONFIRMATION":
        raise ValidationRuleError(f"{name} : lecture en phase CONFIRMATION exigée")
    if request.session_id is not None:
        raise ValidationRuleError(f"{name} : séance déjà attribuée ; la séance attribue son lot elle-même")
    if explored.purpose != "EXPLORATORY":
        raise ValidationRuleError(f"{name} : la décision qui l'admet est celle d'une exploration")
    if result.experiment_id != explored.experiment_id:
        raise ValidationRuleError(f"{name} : résultat d'exploration qui n'est pas celui de la même expérience")
    if "decides_result_id" not in result.metrics:
        raise ValidationRuleError(f"{name} : un résultat de décision d'exploration est exigé")
    if result.status != "COMPLETED" or result.decision != "SUPPORTED":
        raise ValidationRuleError(f"{name} : décision d'exploration {result.decision}, SUPPORTED exigée")
    if explored.claim != "MARKET" or spec.claim != "MARKET":
        raise ValidationRuleError(f"{name} : affirmation MARKET seulement")
    if (explored.strategy_id, explored.strategy_version) != (spec.strategy_id, spec.strategy_version):
        raise ValidationRuleError(f"{name} : la confirmation ne porte pas sur la même stratégie que l'exploration")
    recorded, read = result.metrics.get("witness_declaration"), read_witness_declaration(explored).form
    if recorded != "random_witness" or read != "random_witness":
        raise ValidationRuleError(
            f"{name} : R7 doit avoir été jugé sur la forme structurée du témoin (ADR 0047 § 5) ; "
            f"forme consignée {recorded!r}, forme lue {read!r}"
        )
    check_request(request)
    return read


def _session_seed(finalists: Sequence[Finalist]) -> int:
    if not finalists:
        raise ValidationRuleError("séance du segment scellé sans finaliste")
    families = [finalist.request.spec.strategy_id for finalist in finalists]
    if len(set(families)) != len(families):
        raise ValidationRuleError("une seule finaliste par famille dans la séance")
    seeds = {finalist.request.spec.seed for finalist in finalists}
    if len(seeds) != 1:
        raise ValidationRuleError("graine de séance : chaque finaliste préenregistre la même graine")
    (seed,) = seeds
    return seed


def _open_session(
    finalists: Sequence[Finalist],
    batch_id: UUID,
    *,
    recorder: ExperimentRecorder,
    catalog: DatasetCatalog,
    clock: Clock,
    repository: Path,
) -> list[PreparedRun]:
    """Ouvre l'exécution de chaque finaliste sous le lot de la séance ; un échec clôt celles déjà ouvertes."""
    prepared: list[PreparedRun] = []
    for finalist in finalists:
        request = dataclasses.replace(finalist.request, session_id=batch_id)
        try:
            prepared.append(
                prepare_backtest(request, recorder=recorder, catalog=catalog, clock=clock, repository=repository)
            )
        except Exception as error:
            for item in prepared:
                abort_prepared(item, recorder=recorder, clock=clock, error=error)
            raise
    return prepared


def run_sealed_session(
    finalists: Sequence[Finalist],
    *,
    recorder: ExperimentRecorder,
    catalog: DatasetCatalog,
    clock: Clock,
    repository: Path,
    journal_root: Path,
    bound: BoundThresholds,
) -> SealedSession:
    """``bound`` : seuils de la version 2 en vigueur à l'enregistrement des confirmations."""
    if bound.thresholds.sealed_segment is None:
        raise ValidationRuleError(f"séance du segment scellé : version 2 des seuils (version {bound.version})")
    seed = _session_seed(finalists)
    forms = [_admit(finalist) for finalist in finalists]
    batch_id = uuid7()
    prepared = _open_session(
        finalists, batch_id, recorder=recorder, catalog=catalog, clock=clock, repository=repository
    )
    try:
        recorder.record_session_exposures([item.exposure for item in prepared])  # tout ou rien, avant toute lecture
    except Exception as error:
        for item in prepared:
            abort_prepared(item, recorder=recorder, clock=clock, error=error)
        raise
    reports = tuple(
        run_prepared(item, recorder=recorder, catalog=catalog, clock=clock, journal_root=journal_root, bound=bound)
        for item in prepared
    )
    readings = [
        SealedReading(
            family=finalist.request.spec.strategy_id or "",
            experiment_id=finalist.request.spec.experiment_id,
            spec_sha256=finalist.request.spec.spec_sha256,
            values=tuple(r_values(report.outcomes["REALISTIC"].trades)),
        )
        for finalist, report in zip(finalists, reports, strict=True)
    ]
    verdicts = confirm_sealed_session(readings, bound=bound, seed=seed)
    decisions = tuple(
        decide(
            finalist.request.spec,
            family=None,
            sequential=None,
            market=None,
            bound=bound,
            n_observations=verdict.n,
            sealed=verdict,
            witness_form=form,
        )
        for finalist, verdict, form in zip(finalists, verdicts, forms, strict=True)
    )
    return SealedSession(batch_id=batch_id, reports=reports, verdicts=verdicts, decisions=decisions)


__all__ = ["Finalist", "SealedSession", "run_sealed_session"]
