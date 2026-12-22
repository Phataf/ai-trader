"""Walk-forward de bout en bout (plan 2.4, incrément 5) : une exposition de la région de développement consignée
avant toute lecture, fenêtres hors du segment scellé, positions hors échantillon seulement, purge des positions
tronquées, témoin aléatoire sur les mêmes fenêtres, fenêtres déjà exposées comptées à part, puis décision sur la
famille complète. Données SIMULATED, registre en mémoire : un résultat ne qualifie jamais une stratégie."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from tests.lab_backtest_support import (
    SIM_SYMBOL,
    MemoryRecorder,
    backtest_spec,
    fx_parameters,
    repository_root,
    simulated_dataset,
)
from traderia.core.contracts.lab import DatasetDescriptor, ExperimentResult, ExperimentSpec
from traderia.core.ports import FixedClock
from traderia.lab.backtest import (
    BacktestError,
    BacktestRequest,
    BreakoutParameters,
    BreakoutWitness,
    InstrumentParameters,
    RandomWitness,
    SizingPolicy,
    WalkForwardReport,
    WalkForwardRequest,
    market_evidence,
    run_walk_forward_experiment,
)
from traderia.lab.data import DatasetCatalog
from traderia.lab.registry import DataExposure, has_evidence_prudence
from traderia.lab.validation import (
    WalkForwardScheme,
    correct_family,
    decide,
    decision_result,
    family_members,
    is_qualification_evidence,
    load_validation_config,
    mean_t_test,
)
from traderia.lab.validation.config import BoundThresholds

D = Decimal
BREAKOUT = BreakoutParameters(timeframe="M15", lookback=16, trend_timeframe="H1", target_ranges=D(3))
REGISTERED_AT = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)  # après l'adoption des seuils (version 1)
SCHEME = WalkForwardScheme(mode="ANCHORED", train_trading_days=5, test_trading_days=3, embargo_trading_days=1)


class Lab:
    def __init__(self, root: Path) -> None:
        self.catalog = DatasetCatalog(root / "catalog")
        self.descriptor: DatasetDescriptor = simulated_dataset(self.catalog, bars=4000)
        self.instrument: InstrumentParameters = fx_parameters(self.descriptor.price_source)
        self.recorder = MemoryRecorder(self.catalog)
        self.clock = FixedClock(REGISTERED_AT + timedelta(hours=1))
        self.bound: BoundThresholds = load_validation_config().for_registration(REGISTERED_AT)

    def spec(self, **changes: Any) -> ExperimentSpec:
        values = {"registered_at": REGISTERED_AT, **changes}
        return backtest_spec(self.descriptor, [self.instrument], strategy_id=BreakoutWitness.name, **values)

    def request(
        self, spec: ExperimentSpec | None = None, *, baseline: bool = True, **changes: Any
    ) -> WalkForwardRequest:
        backtest = BacktestRequest(
            **{
                "spec": spec or self.spec(),
                "strategy_factory": lambda seed: BreakoutWitness(seed, BREAKOUT),
                "strategy_config": BREAKOUT.as_config(),
                "instruments": {SIM_SYMBOL: self.instrument},
                "execution_timeframe": "M15",
                "sizing": SizingPolicy(initial_capital=D(1000)),
                **changes,
            }
        )
        factory = (lambda seed: RandomWitness(seed, timeframe="M15", probability=0.1)) if baseline else None
        return WalkForwardRequest(backtest=backtest, scheme=SCHEME, baseline_factory=factory)

    def run(self, request: WalkForwardRequest, **kwargs: Any) -> WalkForwardReport:
        kwargs = {
            "prior_exposures": [],
            "family_experiment_ids": [],
            "equivalences": self.recorder.index,
            **kwargs,
        }
        return run_walk_forward_experiment(
            request,
            recorder=self.recorder,
            catalog=self.catalog,
            clock=self.clock,
            repository=repository_root(),
            bound=self.bound,
            **kwargs,
        )


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    return Lab(tmp_path)


class Shared:
    def __init__(self, root: Path) -> None:
        self.lab = Lab(root)
        self.spec = self.lab.spec()
        self.request = self.lab.request(self.spec)
        self.report = self.lab.run(self.request)
        self.calls = list(self.lab.recorder.calls)


@pytest.fixture(scope="module")
def shared(tmp_path_factory: pytest.TempPathFactory) -> Shared:
    """Une exécution partagée par les tests qui ne font que la lire (le walk-forward coûte plusieurs secondes)."""
    return Shared(tmp_path_factory.mktemp("walk-forward"))


def test_one_exposure_of_the_development_region_precedes_every_read(shared: Shared) -> None:
    report = shared.report
    split = shared.spec.split
    assert split is not None
    assert shared.calls == ["start_run", "closure", "record_exposure", "record_result"]
    assert (report.exposure.role, report.exposure.start, report.exposure.end) == (
        "EXPLORATION",
        split.start,
        split.validation_end,
    )
    assert len(report.windows) >= 3
    for window in report.windows:  # jamais sur la période scellée, embargo de fin de région respecté
        assert split.start <= window.train.start and window.test.end <= split.validation_end
        assert window.train.end <= window.test.start


def test_only_complete_out_of_sample_positions_are_kept(shared: Shared) -> None:
    report = shared.report
    for item in report.walk_forward.windows:
        for observation in item.kept:
            assert observation.window == item.window.index
            assert item.window.test.start <= observation.opened_at
            assert observation.closed_at < item.window.test.end
            assert not observation.truncated  # une position tronquée par la fin de la fenêtre est purgée
    purged = report.result.metrics["purged_positions"]
    kept = report.result.metrics["out_of_sample_positions"]
    assert isinstance(purged, dict) and isinstance(kept, dict)
    assert sum(int(str(v)) for v in purged.values()) == report.walk_forward.purged
    assert {key: report.evaluated[tuple(key.split(":"))] for key in kept} == {  # type: ignore[index]
        key: int(str(kept[key])) + int(str(purged[key])) for key in kept
    }


def test_result_is_inconclusive_with_the_raw_primary_p_value(shared: Shared) -> None:
    report, lab = shared.report, shared.lab
    result = report.result
    values = report.values()
    assert (result.status, result.decision, result.n_observations) == ("COMPLETED", "INCONCLUSIVE", len(values))
    expected = mean_t_test(values, null_value=0.0, alternative="GREATER")
    assert result.p_value == expected.p_value
    assert result.adjusted_p_value is None and result.correction == "NONE"
    hypotheses = result.metrics["hypotheses"]
    assert isinstance(hypotheses, list) and "H-VAL-01" in hypotheses
    assert result.metrics["research_conclusion_only"] is True
    assert result.metrics["validation_config_sha256"] == lab.bound.sha256
    assert "autorisation de trading" in result.analysis
    assert [s.scenario for s in result.cost_scenarios] == [
        "REALISTIC",
        "SPREAD_STRESS",
        "COST_MARKUP",
        "COMBINED_STRESS",
    ]
    baseline = result.metrics["random_baseline_mean_r"]
    assert isinstance(baseline, dict) and set(baseline) == {
        "REALISTIC",
        "SPREAD_STRESS",
        "COST_MARKUP",
        "COMBINED_STRESS",
    }
    assert report.values("BASELINE")  # le témoin a tradé sur les mêmes fenêtres


def test_a_replay_gives_the_same_trades(shared: Shared) -> None:
    one = shared.report.result
    two = shared.lab.run(shared.lab.request(shared.spec)).result
    assert one.metrics["trades_sha256"] == two.metrics["trades_sha256"]
    assert one.p_value == two.p_value


def _prior(lab: Lab, report: WalkForwardReport, **changes: Any) -> DataExposure:
    window = report.windows[1]
    values: dict[str, Any] = {
        **report.exposure.model_dump(),
        "exposure_id": changes.pop("exposure_id", report.exposure.exposure_id),
        "start": window.test.start,
        "end": window.test.start + timedelta(hours=6),
    }
    return DataExposure.model_validate({**values, **changes})


def test_windows_already_exposed_to_the_family_are_counted_apart(shared: Shared) -> None:
    lab, first = shared.lab, shared.report
    other = lab.spec()
    sibling = uuid4()
    exposure = _prior(lab, first, experiment_id=sibling, run_id=uuid4(), exposure_id=uuid4())
    report = lab.run(
        lab.request(other), prior_exposures=[exposure], family_experiment_ids=[sibling, other.experiment_id]
    )
    assert report.walk_forward.previously_exposed_windows == 1
    assert report.result.metrics["previously_exposed_windows"] == 1
    exposed = report.walk_forward.windows[1]
    assert exposed.previously_exposed
    expected_virgin = report.result.n_observations - sum(
        1 for o in exposed.kept if (o.arm, o.scenario) == ("STRATEGY", "REALISTIC")
    )
    assert report.result.metrics["virgin_out_of_sample_realistic"] == expected_virgin
    outsider = lab.run(lab.request(lab.spec()), prior_exposures=[exposure], family_experiment_ids=[])
    assert outsider.walk_forward.previously_exposed_windows == 0  # autre famille : ignorée
    evidence = market_evidence(report, configurations_tested=1, pbo=None, deflated_sharpe=0.99)
    assert evidence.previously_exposed_windows == 1


def test_confirmation_and_refused_exposure(lab: Lab) -> None:
    with pytest.raises(BacktestError, match="segment scellé"):
        lab.run(lab.request(lab.spec(purpose="CONFIRMATORY"), phase="CONFIRMATION"))
    lab.recorder.refuse_exposure = True
    with pytest.raises(RuntimeError, match="refusée"):
        lab.run(lab.request())
    result, _ = lab.recorder.results[-1]
    assert (result.status, result.decision, result.n_observations) == ("ABORTED", "INCONCLUSIVE", 0)


def test_family_decision_counts_every_registered_trial(shared: Shared) -> None:
    lab, experiment, report = shared.lab, shared.spec, shared.report
    abandoned = [uuid4() for _ in range(3)]
    members = family_members([report.result.experiment_id, *abandoned], [report.result])
    assert [m.p_value for m in members] == [report.result.p_value, None, None, None]
    family = correct_family(members, correction="BENJAMINI_HOCHBERG", alpha=0.05)
    assert family.family_size == 4
    decision = decide(
        experiment,
        family=family,
        sequential=None,
        market=None,
        bound=lab.bound,
        n_observations=report.result.n_observations,
    )
    assert decision.evidence_basis == "SIMULATED"
    assert decision.p_value == report.result.p_value
    assert decision.adjusted_p_value is not None and report.result.p_value is not None
    assert math.isclose(decision.adjusted_p_value, min(1.0, 4 * report.result.p_value))  # BH : rang 1 sur 4
    recorded: ExperimentResult = decision_result(
        experiment, decision, base=report.result, result_id=uuid4(), completed_at=lab.clock.now()
    )
    assert recorded.metrics["decides_result_id"] == str(report.result.result_id)
    assert recorded.family_size == 4 and recorded.opened_holdout is None
    assert not is_qualification_evidence(experiment, recorded)
    # données simulées : coûts déclarés, rien à juger ; jamais une preuve citable (jalon 2.4)
    assert (recorded.metrics["execution_prudence"], recorded.metrics["execution_costs"]) == (
        "NOT_APPLICABLE",
        "DECLARED",
    )
    assert not has_evidence_prudence(recorded)
    assert math.isclose(recorded.adjusted_p_value or 0.0, decision.adjusted_p_value)
