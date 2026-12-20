"""Version du moteur imposée par la date d'enregistrement : un résultat de backtest écrit par une autre version, par
exemple une ancienne copie du code après une fusion, est refusé. Une clé absente l'est aussi, sauf là où le moteur
``1.0.0`` ne l'a jamais écrite (résultat interrompu au jour par défaut). La version se déduit en un seul endroit
(``registry.required_engine_version``) ; le moteur l'emploie. Données SIMULATED."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from tests.unit import test_lab_backtest_runner as backtest
from tests.unit import test_lab_backtest_walkforward as walk_forward
from tests.unit import test_lab_server_day_rules as days
from tests.unit.test_lab_server_day_rules import relabel
from traderia.core.contracts.lab import ExperimentResult, ExperimentSpec
from traderia.core.ports import FixedClock
from traderia.lab.backtest import ENGINE_VERSION, TARGET_RULE_ADOPTED_AT, cost_assumptions_text
from traderia.lab.registry import (
    DEFAULT_ENGINE_VERSION,
    SERVER_DAY_ENGINE_VERSION,
    TICK_RULES_ENGINE_VERSION,
    engine_version_refusals,
    required_engine_version,
)

ADOPTED = datetime(2026, 12, 15, tzinfo=UTC)
JUST_BEFORE = ADOPTED - timedelta(microseconds=1)
VERSIONS = (DEFAULT_ENGINE_VERSION, SERVER_DAY_ENGINE_VERSION, TICK_RULES_ENGINE_VERSION)
LATER = FixedClock(ADOPTED + timedelta(days=3))  # exécution après la date : l'horloge ne décide de rien


def test_the_registration_date_and_the_day_give_one_version() -> None:
    assert (TARGET_RULE_ADOPTED_AT, ENGINE_VERSION, VERSIONS) == (ADOPTED, "1.0.0", ("1.0.0", "1.1.0", "1.3.0"))
    assert required_engine_version(JUST_BEFORE, default_day=True) == "1.0.0"
    assert required_engine_version(JUST_BEFORE, default_day=False) == "1.1.0"
    assert required_engine_version(ADOPTED, default_day=True) == "1.3.0"
    assert required_engine_version(ADOPTED, default_day=False) == "1.3.0"


def forged(spec: ExperimentSpec, result: ExperimentResult) -> list[tuple[str | None, bool]]:
    """Le même résultat, réécrit avec chaque version puis sans clé : (version, refusé)."""
    return [(v, bool(engine_version_refusals(spec, relabel(result, engine_version=v)))) for v in (*VERSIONS, None)]


@pytest.mark.parametrize(("registered_at", "accepted"), [(JUST_BEFORE, {"1.0.0", None}), (ADOPTED, {"1.3.0"})])
def test_a_backtest_result_keeps_only_the_version_its_date_requires(
    tmp_path: Path, registered_at: datetime, accepted: set[str | None]
) -> None:
    lab = backtest.Lab(tmp_path)
    lab.clock = LATER
    spec = lab.spec(registered_at=registered_at)
    result = lab.run(lab.request(spec)).result
    assert engine_version_refusals(spec, result) == []  # le moteur actuel écrit la version exigée
    assert forged(spec, result) == [(v, v not in accepted) for v in (*VERSIONS, None)]


def test_a_walk_forward_result_follows_the_same_rule(tmp_path: Path) -> None:
    lab = walk_forward.Lab(tmp_path)
    lab.clock = LATER
    for registered_at, accepted in ((JUST_BEFORE, {"1.0.0", None}), (ADOPTED, {"1.3.0"})):
        spec = lab.spec(registered_at=registered_at)
        result = lab.run(lab.request(spec=spec)).result
        assert engine_version_refusals(spec, result) == []
        assert forged(spec, result) == [(v, v not in accepted) for v in (*VERSIONS, None)]


def test_another_server_day_has_no_default_for_a_missing_key(tmp_path: Path) -> None:
    lab = days.Lab(tmp_path)
    lab.clock = LATER
    day = lab.day()
    for registered_at, accepted in ((JUST_BEFORE, {"1.1.0"}), (ADOPTED, {"1.3.0"})):
        spec = lab.spec(cost_assumptions=cost_assumptions_text([lab.instrument], day), registered_at=registered_at)
        result = lab.run(lab.daily(day, spec=spec)).result
        assert engine_version_refusals(spec, result) == []
        assert forged(spec, result) == [(v, v not in accepted) for v in (*VERSIONS, None)]


def test_an_aborted_run_is_judged_and_an_abandoned_trial_is_not(tmp_path: Path) -> None:
    lab = backtest.Lab(tmp_path)
    lab.clock = FixedClock(ADOPTED)
    spec = lab.spec(registered_at=ADOPTED)
    with pytest.raises(ZeroDivisionError):
        lab.run(lab.request(spec, factory=backtest.Exploding))
    ((aborted, _),) = lab.recorder.results
    assert engine_version_refusals(spec, aborted) == []
    assert engine_version_refusals(spec, relabel(aborted, engine_version="1.0.0"))
    empty = aborted.model_copy(update={"status": "ABANDONED", "metrics": {}, "result_id": uuid4()})
    assert engine_version_refusals(spec, empty) == []  # retiré avant toute exécution : aucun moteur n'a tourné


def test_a_refusal_names_both_versions_and_other_kinds_are_left_alone(tmp_path: Path) -> None:
    lab = backtest.Lab(tmp_path)
    lab.clock = FixedClock(ADOPTED)
    spec = lab.spec(registered_at=ADOPTED)
    result = lab.run(lab.request(spec)).result
    (reason,) = engine_version_refusals(spec, relabel(result, engine_version="1.0.0"))
    assert "1.0.0" in reason and "1.3.0" in reason
    study = spec.model_copy(update={"kind": "SEASONALITY"})
    assert engine_version_refusals(study, relabel(result, engine_version="1.0.0")) == []
    stranger = spec.model_copy(update={"experiment_id": uuid4()})
    assert engine_version_refusals(stranger, result)  # résultat d'une autre expérience
