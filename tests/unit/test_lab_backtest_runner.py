"""Expérience de backtest de bout en bout (plan 2.3, incréments 4 et 5) : préenregistrement vérifié, exposition
consignée avant la lecture, fenêtre lue selon la phase, scénarios brut, réaliste et majorés, résultat et journaux,
rejeu à l'identique, interruption consignée. Registre en mémoire (mêmes règles d'exposition), données simulées."""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from tests.lab_backtest_support import (
    CLOCK_START,
    SIM_SYMBOL,
    MemoryRecorder,
    backtest_spec,
    fx_parameters,
    repository_root,
    simulated_dataset,
)
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import DatasetDescriptor, ExperimentSpec
from traderia.core.ports import FixedClock
from traderia.lab.backtest import (
    EXECUTION_KIND,
    BacktestError,
    BacktestReport,
    BacktestRequest,
    BreakoutParameters,
    BreakoutWitness,
    InstrumentParameters,
    RandomWitness,
    SizingPolicy,
    r_values,
    run_backtest_experiment,
    trade_count,
)
from traderia.lab.backtest.strategy import BacktestStrategy
from traderia.lab.data import DatasetCatalog
from traderia.lab.data.catalog import file_sha256
from traderia.lab.registry.reproducibility import replay_check
from traderia.lab.validation import mean_t_test

D = Decimal
BREAKOUT = BreakoutParameters(timeframe="M15", lookback=16, trend_timeframe="H1", target_ranges=D(3))


class Lab:
    def __init__(self, root: Path, *, bars: int = 3000) -> None:
        self.catalog = DatasetCatalog(root / "catalog")
        self.descriptor: DatasetDescriptor = simulated_dataset(self.catalog, bars=bars)
        self.instrument: InstrumentParameters = fx_parameters(self.descriptor.price_source)
        self.recorder = MemoryRecorder(self.catalog)
        self.journals = root / "journals"
        self.clock = FixedClock(CLOCK_START)

    def spec(self, strategy_id: str = BreakoutWitness.name, **changes: Any) -> ExperimentSpec:
        return backtest_spec(self.descriptor, [self.instrument], strategy_id=strategy_id, **changes)

    def request(
        self,
        spec: ExperimentSpec | None = None,
        factory: Callable[[int], BacktestStrategy] | None = None,
        **changes: Any,
    ) -> BacktestRequest:
        values: dict[str, Any] = {
            "spec": spec or self.spec(),
            "strategy_factory": factory or (lambda seed: BreakoutWitness(seed, BREAKOUT)),
            "strategy_config": BREAKOUT.as_config(),
            "instruments": {SIM_SYMBOL: self.instrument},
            "execution_timeframe": "M15",
            "sizing": SizingPolicy(initial_capital=D(1000)),
        }
        return BacktestRequest(**{**values, **changes})

    def run(self, request: BacktestRequest) -> BacktestReport:
        return run_backtest_experiment(
            request,
            recorder=self.recorder,
            catalog=self.catalog,
            clock=self.clock,
            repository=repository_root(),
            journal_root=self.journals,
        )


@pytest.fixture
def lab(tmp_path: Path) -> Lab:
    return Lab(tmp_path)


def test_exploration_end_to_end(lab: Lab) -> None:
    request = lab.request()
    report = lab.run(request)
    result = report.result
    split = request.spec.split
    assert split is not None
    assert lab.recorder.calls == ["start_run", "closure", "record_exposure", "record_result"]
    assert (report.exposure.role, report.exposure.start, report.exposure.end) == (
        "EXPLORATION",
        split.start,
        split.validation_end,
    )
    assert (result.status, result.decision, result.claim, result.n_unit) == (
        "COMPLETED",
        "INCONCLUSIVE",
        "TECHNICAL",
        "TRADES",
    )
    assert result.opened_holdout is None
    assert result.data_origins == (DataOrigin.SIMULATED,)  # provenance des seules données de marché
    assert result.metrics["execution_kind"] == EXECUTION_KIND
    assert result.metrics["market_data_origins"] == ["SIMULATED"]
    assert "jamais une qualification prospective" in result.analysis
    assert [s.scenario for s in result.cost_scenarios] == [
        "REALISTIC",
        "SPREAD_STRESS",
        "COST_MARKUP",
        "COMBINED_STRESS",
    ]
    gross = result.metrics["gross"]
    assert isinstance(gross, dict)
    assert result.n_observations == trade_count(report.outcomes["REALISTIC"]) >= 10
    assert gross["n_trades"] == trade_count(report.outcomes["GROSS"])
    for outcome in report.outcomes.values():  # rien n'est décidé ni exécuté hors de la fenêtre lue
        assert outcome.last_decision_at is not None and outcome.last_decision_at <= split.validation_end
        assert all(t.closed_at <= split.validation_end for t in outcome.trades)


def test_gross_net_and_adverse_costs_are_ordered(lab: Lab) -> None:
    report = lab.run(
        lab.request(
            factory=lambda seed: RandomWitness(seed, timeframe="M15", probability=0.1),
            spec=lab.spec(strategy_id=RandomWitness.name),
        )
    )
    costs = {
        name: sum(t.commission + t.swap - t.spread_cost - t.slippage_cost for t in o.trades) / max(len(o.trades), 1)
        for name, o in report.outcomes.items()
    }
    assert costs["GROSS"] == 0
    assert costs["COMBINED_STRESS"] < costs["REALISTIC"] < 0  # coûts moyens par trade : plus lourds sous stress
    assert costs["SPREAD_STRESS"] < costs["REALISTIC"] and costs["COST_MARKUP"] < costs["REALISTIC"]
    overview = report.result.metrics["performance_overview"]
    assert isinstance(overview, dict) and set(overview) == set(report.outcomes)


def test_journals_are_written_hashed_and_cited(lab: Lab) -> None:
    report = lab.run(lab.request())
    assert len(report.result.artifacts) == 5
    for artifact in report.result.artifacts:
        path, digest = artifact.split(" sha256:")
        target = lab.journals / path
        assert file_sha256(target) == digest
        table = pq.read_table(target)
        assert set(table.column("data_origin_of_execution").to_pylist()) <= {"SIMULATED"}
    realistic = next(s for s in report.result.cost_scenarios if s.scenario == "REALISTIC")
    assert pq.read_table(lab.journals / report.result.artifacts[1].split(" ")[0]).num_rows == len(
        report.outcomes["REALISTIC"].trades
    )
    assert isinstance(realistic.metrics["trades_sha256"], str)


def test_a_replay_gives_the_same_fingerprint(lab: Lab) -> None:
    spec = lab.spec()
    one = lab.run(lab.request(spec=spec)).result
    two = lab.run(lab.request(spec=spec)).result
    check = replay_check(one, two, check_id=one.result_id, checked_at=CLOCK_START)
    assert check.matched, check.differences
    assert one.artifacts != two.artifacts  # journaux distincts par exécution, contenu identique
    other_seed = lab.run(lab.request(spec=lab.spec(seed=12))).result
    assert other_seed.metrics["gross"] == one.metrics["gross"]  # le témoin de cassure ne dépend pas de la graine


def test_confirmation_reads_only_its_sealed_segment_and_records_it_opened(lab: Lab) -> None:
    spec = lab.spec(purpose="CONFIRMATORY")
    report = lab.run(lab.request(spec=spec, phase="CONFIRMATION"))
    assert spec.split is not None
    assert (report.exposure.role, report.exposure.start, report.exposure.end) == (
        "CONFIRMATION",
        spec.split.validation_end,
        spec.split.end,
    )
    assert report.result.opened_holdout == spec.sealed_segment()
    first = min(t.opened_at for o in report.outcomes.values() for t in o.trades)
    assert first >= spec.split.validation_end
    with pytest.raises(Exception, match="confirmation"):
        lab.run(lab.request(spec=spec, phase="CONFIRMATION"))  # segment déjà ouvert : plus de confirmation


@pytest.mark.parametrize(
    ("make", "message"),
    [
        (lambda lab: lab.request(spec=lab.spec(register=False)), "préenregistrée"),
        (lambda lab: lab.request(spec=lab.spec().model_copy(update={"seed": 99})), "préenregistrée"),
        (lambda lab: lab.request(spec=lab.spec(cost_assumptions="autres coûts")), "cost_assumptions"),
        (lambda lab: lab.request(spec=lab.spec(strategy_id="other-strategy")), "stratégie"),
        (lambda lab: lab.request(phase="CONFIRMATION"), "segment scellé"),
        (lambda lab: lab.request(spec=lab.spec(purpose="CONFIRMATORY")), "segment scellé"),
        (
            lambda lab: lab.request(instruments={SIM_SYMBOL: fx_parameters("sim-other")}),
            "cost_assumptions|source de prix",
        ),
    ],
)
def test_requests_that_bypass_registration_or_phases_are_refused_before_anything(
    lab: Lab, make: Callable[[Lab], BacktestRequest], message: str
) -> None:
    with pytest.raises(BacktestError, match=message):
        lab.run(make(lab))
    assert lab.recorder.calls == []
    assert not lab.journals.exists()


def test_a_refused_exposure_reads_nothing(lab: Lab) -> None:
    lab.recorder.refuse_exposure = True
    with pytest.raises(RuntimeError, match="exposition refusée"):
        lab.run(lab.request())
    assert lab.recorder.calls == ["start_run", "closure", "record_exposure", "record_result"]
    ((result, _),) = lab.recorder.results
    assert (result.status, result.opened_holdout, result.n_observations) == ("ABORTED", None, 0)
    assert not lab.journals.exists()


class Exploding:
    def __init__(self, seed: int) -> None:
        self.inner = BreakoutWitness(seed, BREAKOUT)
        self.calls = 0

    @property
    def ref(self) -> Any:
        return self.inner.ref

    @property
    def timeframes(self) -> Any:
        return self.inner.timeframes

    def on_bar(self, view: Any, book: Any) -> Any:
        self.calls += 1
        if self.calls > 50:
            raise ZeroDivisionError("panne simulée")
        return self.inner.on_bar(view, book)


def test_an_interrupted_run_is_recorded_as_aborted_then_raised(lab: Lab) -> None:
    with pytest.raises(ZeroDivisionError):
        lab.run(lab.request(factory=Exploding))
    ((result, run_id),) = lab.recorder.results
    assert (result.status, result.decision, run_id) == ("ABORTED", "INCONCLUSIVE", lab.recorder.runs[0].run_id)
    assert result.metrics == {"execution_kind": EXECUTION_KIND, "error": "ZeroDivisionError"}
    assert result.reproducibility is not None


def test_the_result_carries_the_raw_primary_p_value_only(lab: Lab) -> None:
    report = lab.run(lab.request())
    values = r_values(report.outcomes["REALISTIC"].trades)
    expected = mean_t_test(values, null_value=0.0, alternative="GREATER")
    result = report.result
    assert result.p_value == expected.p_value
    assert (result.decision, result.adjusted_p_value, result.correction) == ("INCONCLUSIVE", None, "NONE")
    primary = result.metrics["primary_test"]
    assert isinstance(primary, dict) and primary["n"] == len(values) == result.n_observations
    assert primary["validation_config"] is None  # aucun seuil fourni : le t-test n'en dépend pas
