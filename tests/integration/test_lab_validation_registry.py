"""Décision de la 2.4 consignée dans le vrai registre, sur une base jetable : famille lue au registre (essais
abandonnés compris), premier résultat non invalidé, résultat de décision consigné avec sa propre exécution (la base
lie chaque résultat mené à terme à une exécution unique), refus de réutiliser l'exécution du résultat d'exécution."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from tests.contract.test_lab_contracts import REPRO, TEST, merged, result_data
from tests.integration.test_lab_registry_rules import ABANDON, Lab, engine_metrics
from tests.pg_support import PgTestDatabase
from traderia.core.contracts.lab import ExperimentResult, ExperimentSpec
from traderia.lab.registry import FamilyClosedError, PgLabRegistry, ResearchRun
from traderia.lab.validation import (
    correct_family,
    decide,
    decision_result,
    family_members,
    is_qualification_evidence,
    load_validation_config,
)

pytestmark = pytest.mark.integration


@pytest.fixture
def world(pg_db: PgTestDatabase) -> Iterator[Lab]:
    with pg_db.child() as child:
        yield Lab(PgLabRegistry(child.as_role("tia_lab")))


# Enregistrée à l'heure courante (la base refuse un registered_at éloigné de son horloge, 0010) : depuis le
# 2026-12-17, ce sont les seuils de la version 2, dont le protocole (N13-bis) impose le bootstrap par blocs, alpha au
# plus 0.05 et au moins 200 trades dans la région de développement.
V2_TEST = merged(TEST, statistic="block-bootstrap-mean", alpha=0.05, correction="BENJAMINI_HOCHBERG")
V2_MIN_SAMPLE = 200


def register(world: Lab, **over: Any) -> ExperimentSpec:
    return world.experiment(claim="TECHNICAL", primary_test=V2_TEST, min_sample=V2_MIN_SAMPLE, **over)


def executed(world: Lab, spec: ExperimentSpec, run: ResearchRun, p_value: float, at: datetime) -> ExperimentResult:
    data = result_data(
        experiment_id=spec.experiment_id,
        claim=spec.claim,
        completed_at=at,
        decision="INCONCLUSIVE",
        p_value=p_value,
        adjusted_p_value=None,
        correction="NONE",
        family_size=None,
        n_observations=spec.min_sample,  # échantillon préenregistré atteint : la décision porte le test principal
        reproducibility={**REPRO, "spec_sha256": spec.spec_sha256},
    )
    metrics = {**data["metrics"], **engine_metrics(spec, "COMPLETED")}
    item = ExperimentResult.model_validate({**data, "metrics": metrics})
    world.registry.record_result(item, run.run_id)
    return item


def test_a_family_decision_is_recorded_with_its_own_run(world: Lab) -> None:
    spec = register(world, family="wf-decision")
    sibling = register(world, family="wf-decision")
    REGISTERED = max(spec.registered_at, sibling.registered_at)  # noqa: N806
    world.result(sibling, None, completed_at=REGISTERED + timedelta(minutes=30), **ABANDON)
    run = world.run(spec, at=REGISTERED + timedelta(hours=1))
    world.registry.record_exposure(world.exposure(spec, run, role="EXPLORATION"))
    base = executed(world, spec, run, 0.01, REGISTERED + timedelta(hours=2))
    rerun = world.run(spec, at=REGISTERED + timedelta(hours=3))
    world.registry.record_exposure(world.exposure(spec, rerun, role="EXPLORATION"))
    executed(world, spec, rerun, 0.0001, REGISTERED + timedelta(hours=4))  # meilleur, mais jamais retenu

    family = [item.experiment_id for item in world.registry.family_experiments(spec.family)]
    assert set(family) >= {spec.experiment_id, sibling.experiment_id}
    results = [r for experiment_id in family for r in world.registry.results(experiment_id)]
    members = family_members(family, results)
    by_id = {m.experiment_id: m.p_value for m in members}
    assert (by_id[spec.experiment_id], by_id[sibling.experiment_id]) == (0.01, None)

    test = spec.primary_test
    assert test is not None
    bound = load_validation_config().for_registration(spec.registered_at)
    assert bound.thresholds.protocol_v2  # la décision est jugée sous le protocole en vigueur à l'enregistrement
    corrected = correct_family(members, correction=test.correction, alpha=test.alpha)
    decision = decide(
        spec, family=corrected, sequential=None, market=None, bound=bound, n_observations=base.n_observations
    )
    decision_run = world.run(spec, at=REGISTERED + timedelta(hours=5))
    recorded = decision_result(
        spec, decision, base=base, result_id=uuid4(), completed_at=REGISTERED + timedelta(hours=6)
    )
    with pytest.raises(IntegrityError):  # l'exécution du résultat d'exécution n'en porte pas un second
        world.registry.record_result(recorded, run.run_id)
    world.registry.record_result(recorded, decision_run.run_id)
    stored = world.registry.results(spec.experiment_id)[-1]
    assert stored.result_id == recorded.result_id
    assert (stored.family_size, stored.p_value) == (len(family), 0.01)
    assert stored.metrics["decides_result_id"] == str(base.result_id)
    assert stored.metrics["research_conclusion_only"] is True
    assert not is_qualification_evidence(spec, stored)
    assert world.registry.open_runs(spec.experiment_id) == []


def test_a_family_closes_after_a_confirmation_but_not_after_an_exploration(world: Lab) -> None:
    def open_segment(spec: ExperimentSpec, role: str, start: datetime, end: datetime) -> None:
        run = world.run(spec, at=spec.registered_at + timedelta(minutes=1))
        world.registry.record_exposure(world.exposure(spec, run, role=role, start=start, end=end))

    explored = register(world, family="wf-open")
    open_segment(explored, "EXPLORATION", datetime(2025, 1, 1, tzinfo=UTC), datetime(2025, 3, 1, tzinfo=UTC))
    register(world, family="wf-open")  # une exploration ne ferme pas la famille
    assert not world.registry.family_closed("wf-open")

    confirmed = register(world, family="wf-closed")
    # période distincte de l'exploration : une confirmation ne lit jamais des données déjà explorées
    open_segment(confirmed, "CONFIRMATION", datetime(2025, 6, 1, tzinfo=UTC), datetime(2025, 9, 1, tzinfo=UTC))
    assert world.registry.family_closed("wf-closed")
    with pytest.raises(FamilyClosedError, match="fermée"):
        register(world, family="wf-closed")
    assert [s.experiment_id for s in world.registry.family_experiments("wf-closed")] == [confirmed.experiment_id]
    register(world, family="wf-closed-2")  # une nouvelle hypothèse ouvre une nouvelle famille
