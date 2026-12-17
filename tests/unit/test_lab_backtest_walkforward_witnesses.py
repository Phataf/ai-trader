"""Walk-forward en version 2 des seuils (N13-bis) : les 199 témoins aléatoires, dérivés de la graine de l'expérience,
tournent sur les mêmes fenêtres et les mêmes barres, au scénario de coûts ``REALISTIC``, sous la même purge ; leurs
moyennes hors échantillon forment la distribution du témoin. En version 1, rien ne change. Données SIMULATED,
registre en mémoire : un résultat ne qualifie jamais une stratégie."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from tests.lab_backtest_support import MemoryRecorder
from tests.unit.test_lab_backtest_walkforward import Lab
from traderia.core.contracts.lab import ExperimentSpec, PrimaryTest
from traderia.core.ports import FixedClock
from traderia.lab.backtest import BacktestError, WalkForwardReport, market_evidence
from traderia.lab.validation import load_validation_config, witness_seeds

pytestmark = pytest.mark.slow

V2_AT = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)  # après l'adoption de la version 2
SEEDS = 199
V2_TEST = PrimaryTest(
    metric="mean_r",
    statistic="block-bootstrap-mean",
    alternative="GREATER",
    alpha=0.05,
    correction="BENJAMINI_HOCHBERG",
)


class V2Lab(Lab):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.clock = FixedClock(V2_AT + timedelta(hours=1))
        self.bound = load_validation_config().for_registration(V2_AT)

    def spec(self, **changes: Any) -> ExperimentSpec:
        return super().spec(**{"registered_at": V2_AT, "primary_test": V2_TEST, "min_sample": 200, **changes})


class Shared:
    def __init__(self, root: Path) -> None:
        self.lab = V2Lab(root)
        self.spec = self.lab.spec()
        self.request = self.lab.request(self.spec)
        self.report = self.lab.run(self.request)


@pytest.fixture(scope="module")
def shared(tmp_path_factory: pytest.TempPathFactory) -> Shared:
    """Une exécution partagée : 199 témoins coûtent plusieurs secondes."""
    return Shared(tmp_path_factory.mktemp("walk-forward-v2"))


def test_the_v2_bound_is_in_force() -> None:
    assert load_validation_config().for_registration(V2_AT).version == "2"


def test_v2_runs_the_199_witnesses_from_the_experiment_seed(shared: Shared) -> None:
    report = shared.report
    assert report.witness_seeds == witness_seeds(shared.spec.seed, SEEDS)
    means = report.witness_means()
    assert means is not None and len(means) == SEEDS
    assert all(math.isfinite(value) for value in means)
    assert len(set(means)) > 1  # des graines différentes donnent des entrées différentes
    metrics = shared.report.result.metrics
    assert metrics["witness_seeds"] == SEEDS
    assert metrics["witness_means_r"] == list(means)


def test_witnesses_trade_in_the_realistic_scenario_only(shared: Shared) -> None:
    report = shared.report
    witnesses = [o for o in report.walk_forward.out_of_sample if o.arm == "WITNESS"]
    assert witnesses
    assert {o.scenario for o in witnesses} == {"REALISTIC"}
    assert {o.witness for o in witnesses} <= set(range(SEEDS))
    assert all(o.witness is None for o in report.walk_forward.out_of_sample if o.arm != "WITNESS")
    assert ("WITNESS", "SPREAD_STRESS") not in report.evaluated


def test_witnesses_obey_the_same_windows_and_purge(shared: Shared) -> None:
    for item in shared.report.walk_forward.windows:
        for observation in item.kept:
            if observation.arm != "WITNESS":
                continue
            assert observation.window == item.window.index
            assert item.window.test.start <= observation.opened_at
            assert observation.closed_at < item.window.test.end
            assert not observation.truncated


def test_each_witness_mean_is_its_own_out_of_sample_mean(shared: Shared) -> None:
    report = shared.report
    means = report.witness_means()
    assert means is not None
    for index in (0, 99, SEEDS - 1):
        values = [o.value for o in report.walk_forward.out_of_sample if o.arm == "WITNESS" and o.witness == index]
        assert means[index] == pytest.approx(math.fsum(values) / len(values))


def test_market_evidence_carries_the_witness_distribution(shared: Shared) -> None:
    evidence = market_evidence(shared.report, configurations_tested=1, pbo=None, deflated_sharpe=None)
    assert evidence.witness_means == shared.report.witness_means()


def test_a_replay_gives_the_same_witnesses(shared: Shared) -> None:
    again = shared.lab.run(shared.lab.request(shared.spec))
    assert again.witness_means() == shared.report.witness_means()
    assert again.result.metrics["trades_sha256"] == shared.report.result.metrics["trades_sha256"]


def test_without_a_witness_factory_there_is_no_distribution(tmp_path: Path) -> None:
    lab = V2Lab(tmp_path)
    report = lab.run(lab.request(lab.spec(), baseline=False))
    assert (report.witness_seeds, report.witness_means()) == ((), None)
    assert "witness_seeds" not in report.result.metrics
    evidence = market_evidence(report, configurations_tested=1, pbo=None, deflated_sharpe=None)
    assert evidence.witness_means is None


def test_version_1_runs_no_witness_distribution(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    report: WalkForwardReport = lab.run(lab.request(lab.spec()))
    assert (report.witness_seeds, report.witness_means()) == ((), None)
    assert not any(o.arm == "WITNESS" for o in report.walk_forward.out_of_sample)
    assert "witness_seeds" not in report.result.metrics


def test_v2_refuses_a_specification_outside_the_protocol_before_any_record(tmp_path: Path) -> None:
    lab = V2Lab(tmp_path)
    t_test = lab.spec(primary_test=V2_TEST.model_copy(update={"statistic": "mean-r-t-test"}))
    with pytest.raises(BacktestError, match="protocole"):
        lab.run(lab.request(t_test))
    assert isinstance(lab.recorder, MemoryRecorder)
    assert lab.recorder.calls == []
