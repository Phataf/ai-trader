"""``PgLabRegistry.record_result`` refuse un résultat de backtest écrit par une autre version du moteur que celle que
sa date d'enregistrement impose (``registry.engine_version_refusals``). Base jetable.

Une expérience ne s'enregistre qu'à l'heure de la base (0010) : le cas « avant la date » déplace donc la date dans le
futur, le temps du test, au lieu d'antidater l'enregistrement."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any
from uuid import uuid4

import pytest

from tests.contract.test_lab_contracts import REPRO, result_data
from tests.integration.test_lab_registry_rules import ABANDON, T0, Lab
from tests.pg_support import PgTestDatabase
from traderia.core.contracts.lab import ExperimentResult, ExperimentSpec
from traderia.lab.registry import LabRegistryError, PgLabRegistry, ResearchRun
from traderia.lab.registry import server_day as days

pytestmark = pytest.mark.integration

ABSENT = object()


@pytest.fixture
def world(pg_db: PgTestDatabase) -> Iterator[Lab]:
    with pg_db.child() as child:
        yield Lab(PgLabRegistry(child.as_role("tia_lab")))


def executed(world: Lab) -> tuple[ExperimentSpec, ResearchRun]:
    spec = world.experiment(claim="TECHNICAL")
    run = world.run(spec)
    world.registry.record_exposure(world.exposure(spec, run, role="EXPLORATION"))
    return spec, run


def written(spec: ExperimentSpec, version: Any) -> ExperimentResult:
    """Un résultat de backtest mené à terme, avec ``version`` ou sans clé (``ABSENT``)."""
    metrics: dict[str, Any] = {"mean-r": -0.04}
    if version is not ABSENT:
        metrics["engine_version"] = version
    data = result_data(
        experiment_id=spec.experiment_id,
        claim=spec.claim,
        completed_at=T0 + timedelta(hours=2),
        reproducibility={**REPRO, "spec_sha256": spec.spec_sha256},
        metrics=metrics,
    )
    return ExperimentResult.model_validate({**data, "result_id": uuid4()})


def stored(world: Lab, spec: ExperimentSpec) -> list[Any]:
    return [r.metrics.get("engine_version", "<absente>") for r in world.registry.results(spec.experiment_id)]


@pytest.mark.parametrize(("version", "reason"), [("1.0.0", "'1.0.0'"), ("1.1.0", "'1.1.0'"), (ABSENT, "absente")])
def test_after_the_date_only_1_3_0_is_recorded(world: Lab, version: Any, reason: str) -> None:
    spec, run = executed(world)
    assert spec.registered_at >= days.TARGET_RULE_ADOPTED_AT
    with pytest.raises(LabRegistryError, match=rf"version du moteur {reason}.*impose 1\.3\.0"):
        world.registry.record_result(written(spec, version), run.run_id)
    assert stored(world, spec) == []
    world.registry.record_result(written(spec, "1.3.0"), run.run_id)
    assert stored(world, spec) == ["1.3.0"]


@pytest.mark.parametrize(("version", "accepted"), [("1.3.0", False), ("1.0.0", True), (ABSENT, True)])
def test_before_the_date_a_1_3_0_result_is_refused(
    world: Lab, monkeypatch: pytest.MonkeyPatch, version: Any, accepted: bool
) -> None:
    spec, run = executed(world)
    monkeypatch.setattr(days, "TARGET_RULE_ADOPTED_AT", spec.registered_at + timedelta(days=1))
    result = written(spec, version)
    if accepted:
        world.registry.record_result(result, run.run_id)
        assert stored(world, spec) == ["<absente>" if version is ABSENT else version]
        return
    with pytest.raises(LabRegistryError, match=r"version du moteur '1\.3\.0'.*impose 1\.0\.0"):
        world.registry.record_result(result, run.run_id)
    assert stored(world, spec) == []


def test_an_abandoned_trial_and_another_kind_are_not_judged(world: Lab) -> None:
    spec = world.experiment(claim="TECHNICAL")
    abandoned = ExperimentResult.model_validate({**written(spec, ABSENT).model_dump(), **ABANDON})
    world.registry.record_result(abandoned, None)  # retiré avant toute exécution : aucun moteur n'a tourné
    study = world.experiment(claim="TECHNICAL", kind="SEASONALITY")
    study_run = world.run(study)
    world.registry.record_exposure(world.exposure(study, study_run, role="EXPLORATION"))
    world.registry.record_result(written(study, "1.0.0"), study_run.run_id)
    assert stored(world, study) == ["1.0.0"]
