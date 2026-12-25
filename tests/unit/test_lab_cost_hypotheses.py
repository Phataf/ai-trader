"""Plusieurs hypothèses de coûts dans un même rapport : la référence et des scénarios plus défavorables, sur les mêmes
données simulées. Chaque coût est « déclaré, non mesuré », aucun n'est dit certain ni maximal, et aucune hypothèse
n'admet une stratégie."""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from tests.contract.test_lab_contracts import strategy_data
from tests.lab_backtest_support import (
    CLOCK_START,
    SIM_SYMBOL,
    MemoryRecorder,
    backtest_spec,
    fx_parameters,
    repository_root,
)
from tests.unit.test_lab_backtest_runner import BREAKOUT
from tests.unit.test_lab_exploratory_file import clean, with_result
from tests.unit.test_lab_gate2 import spread_over, weekdays
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.enums import ValidationStatus
from traderia.core.contracts.lab import StrategySpec, StrategyStatusChange
from traderia.core.ports import FixedClock
from traderia.lab.backtest import (
    DECLARED_COST_MENTION,
    BacktestReport,
    BacktestRequest,
    BreakoutWitness,
    InstrumentParameters,
    InstrumentParametersError,
    SizingPolicy,
    Sourced,
    declared,
    run_backtest_experiment,
)
from traderia.lab.backtest.cost_hypotheses import (
    COSTS_NOTE,
    CostHypothesesError,
    CostHypothesesReport,
    compare_cost_hypotheses,
    hypothesis_request,
    with_declared_costs,
)
from traderia.lab.backtest.exploratory import explore
from traderia.lab.backtest.gate2 import AMOUNTS_WITHHELD, SPREAD_NOTE, assess_gate2, gate2_subperiods
from traderia.lab.backtest.instruments import ROLLOVER_RULE_ADOPTED_AT
from traderia.lab.data import DatasetCatalog, generate_simulated
from traderia.lab.data.simulated import SimulationParameters, VolatilityRegime
from traderia.lab.library import candidate_refusals
from traderia.lab.registry import evidence_refusals, has_evidence_prudence
from traderia.lab.registry.server_day import DayStart, ServerDay
from traderia.lab.validation import TradingCalendar, is_qualification_evidence

pytestmark = pytest.mark.unit

D = Decimal
START = datetime(2024, 1, 8, tzinfo=UTC)  # avant la période déjà vue par le cadrage
SOURCE = "valeur fictive de test"
AMOUNTS = {
    "margin_rate": "0.01",
    "spread_floor_points": "10",
    "commission_per_lot_per_side": "3.5",
    "slippage_points": "2",
    "swap_long_points": "-7.69",
    "swap_short_points": "-7.69",
    "rollover_utc_minute": "1320",
}
HARDER = {
    "margin_rate": "0.02",
    "spread_floor_points": "20",
    "commission_per_lot_per_side": "7",
    "slippage_points": "6",
    "swap_long_points": "-15.38",
    "swap_short_points": "-23.07",
}
SOFTER = {
    "margin_rate": "0.005",
    "spread_floor_points": "9",
    "commission_per_lot_per_side": "3",
    "slippage_points": "1",
    "swap_long_points": "-7.68",
    "swap_short_points": "-1",
}
OTHER_BREAKOUT = dataclasses.replace(BREAKOUT, lookback=17)
Case = tuple[BacktestRequest, BacktestReport]


def labelled(price_source: str, **changes: Sourced) -> InstrumentParameters:
    costs = {name: declared(amount, f"{DECLARED_COST_MENTION} : {SOURCE}") for name, amount in AMOUNTS.items()}
    return fx_parameters(price_source, **{**costs, **changes})


def changed(parameters: InstrumentParameters, version: str, **changes: str) -> InstrumentParameters:
    values = {name: D(value) for name, value in changes.items()}
    return with_declared_costs(parameters, values, version=version, source=SOURCE)


class Study:
    """Un jeu simulé d'avant la période déjà vue, une stratégie témoin et trois hypothèses de coûts."""

    def __init__(self, root: Path) -> None:
        self.catalog = DatasetCatalog(root / "catalog")
        self.descriptor, _ = generate_simulated(
            self.catalog,
            SimulationParameters(
                symbol=SIM_SYMBOL,
                timeframe="M15",
                start=START,
                bars=3000,
                initial_price=D("1.10000"),
                digits=5,
                spread_points=12,
                regimes=(VolatilityRegime(label="calm", annual_volatility=0.1, mean_duration_bars=400),),
            ),
            seed=7,
            dataset_id="sim-cost-hypotheses",
            version="1.0.0",
            title="FX simulé pour les hypothèses de coûts",
            clock=FixedClock(CLOCK_START),
        )
        self.recorder = MemoryRecorder(self.catalog)
        self.root = root
        self.base = labelled(self.descriptor.price_source)
        self.reference = BacktestRequest(
            spec=backtest_spec(self.descriptor, [self.base], strategy_id=BreakoutWitness.name),
            strategy_factory=lambda seed: BreakoutWitness(seed, BREAKOUT),
            strategy_config=BREAKOUT.as_config(),
            instruments={SIM_SYMBOL: self.base},
            execution_timeframe="M15",
            sizing=SizingPolicy(initial_capital=D(1000)),
        )
        wider = changed(self.base, "1.1.0", spread_floor_points="20")
        self.requests = [
            self.reference,
            self.variant(wider),
            self.variant(changed(self.base, "1.2.0", **HARDER)),
        ]
        self.cases: list[Case] = [(request, clean(self.run(request))) for request in self.requests]
        exposure = self.cases[0][1].exposure
        self.window = (exposure.start, exposure.end)
        self.calendar: TradingCalendar = weekdays(*self.window)

    def variant(self, parameters: InstrumentParameters, reference: BacktestRequest | None = None) -> BacktestRequest:
        return hypothesis_request(
            reference or self.reference,
            parameters,
            experiment_id=uuid4(),
            registered_at=CLOCK_START,
            title="hypothèse de coûts fictive",
        )

    def run(self, request: BacktestRequest) -> BacktestReport:
        return run_backtest_experiment(
            request,
            recorder=self.recorder,
            catalog=self.catalog,
            clock=FixedClock(CLOCK_START),
            repository=repository_root(),
            journal_root=self.root / "journals",
        )

    def compare(self, cases: Sequence[Case] | None = None) -> CostHypothesesReport:
        return compare_cost_hypotheses(self.cases if cases is None else cases, self.calendar)


@pytest.fixture(scope="module")
def study(tmp_path_factory: pytest.TempPathFactory) -> Study:
    return Study(Path(tmp_path_factory.mktemp("cost-hypotheses")))


# --- les coûts d'une hypothèse --------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", AMOUNTS)
def test_a_changed_cost_keeps_the_exact_mention(study: Study, name: str) -> None:
    found = changed(study.base, "1.1.0", **{name: AMOUNTS[name]}).sourced()[name]
    assert found.basis == "DECLARED_ASSUMPTION"
    assert found.reference == f"déclaré, non mesuré : {SOURCE}"


@pytest.mark.parametrize("name", ["tick_value", "contract_size", "swap_triple_weekday", "inconnu"])
def test_only_a_cost_changes_never_a_characteristic(study: Study, name: str) -> None:
    with pytest.raises(CostHypothesesError, match=name):
        changed(study.base, "1.1.0", **{name: "1"})


@pytest.mark.parametrize("source", ["", "   "])
def test_a_hypothesis_without_a_source_is_refused(study: Study, source: str) -> None:
    with pytest.raises(InstrumentParametersError, match="référence attendue"):
        with_declared_costs(study.base, {"slippage_points": D(3)}, version="1.1.0", source=source)


@pytest.mark.parametrize(
    ("name", "amount"), [("slippage_points", "0"), ("swap_long_points", "0"), ("swap_short_points", "1")]
)
def test_an_unknown_cost_is_never_free(study: Study, name: str, amount: str) -> None:
    with pytest.raises(InstrumentParametersError, match=name):
        changed(study.base, "1.1.0", **{name: amount})


def test_two_sets_of_costs_never_share_a_version(study: Study) -> None:
    with pytest.raises(CostHypothesesError, match="version"):
        changed(study.base, study.base.version, slippage_points="3")


# --- l'expérience d'une hypothèse -----------------------------------------------------------------------------------


def test_each_hypothesis_is_its_own_registered_experiment(study: Study) -> None:
    specs = [request.spec for request in study.requests]
    assert len({spec.experiment_id for spec in specs}) == len({spec.spec_sha256 for spec in specs}) == 3
    assert [spec.parent_experiment_id for spec in specs] == [None, *[specs[0].experiment_id] * 2]
    assert len({spec.family for spec in specs}) == 1  # chaque hypothèse compte comme un essai de la famille
    assert len(study.recorder.results) == 3


def test_a_swap_minute_that_misreads_the_weekday_is_refused_before_registration(study: Study) -> None:
    with pytest.raises(InstrumentParametersError, match="avant 14 h UTC"):
        hypothesis_request(
            study.reference,
            changed(study.base, "1.1.0", rollover_utc_minute="60"),
            experiment_id=uuid4(),
            registered_at=ROLLOVER_RULE_ADOPTED_AT,
            title="passage trop tôt",
        )


# --- le rapport -----------------------------------------------------------------------------------------------------


def test_the_measures_are_those_of_each_exploratory_report(study: Study) -> None:
    found = study.compare()
    assert [item.measures for item in found.hypotheses] == [explore(r, study.calendar) for _, r in study.cases]
    assert all(item.measures.n_trades > 0 for item in found.hypotheses)


def test_every_hypothesis_shows_its_costs_each_one_labelled(study: Study) -> None:
    lines = study.compare().text().splitlines()
    costs = [line for line in lines if line.startswith("Coûts")]
    assert len(costs) == 3
    for line in costs:
        assert line.count("(déclaré, non mesuré)") == len(AMOUNTS)
    for value in HARDER.values():
        assert f" {value} (déclaré, non mesuré)" in costs[2]
    assert "illimitée, hypothèse du moteur" in costs[0]


def test_the_header_and_the_mentions_are_fixed(study: Study) -> None:
    lines = study.compare().text().splitlines()
    assert "SIMULATED" in lines[0] and "jamais une mesure XM" in lines[0]
    assert lines[1:3] == ["Rapport exploratoire, non admissible", "Ce rapport ne prouve aucune rentabilité réelle."]
    assert lines[3] == (
        "Mentions : coûts déclarés, non mesurés ; exécution simulée, pas une mesure XM ; non admissible."
    )
    assert "Aucune admission" in lines[-1]


def test_no_cost_is_presented_as_measured_certain_or_maximal(study: Study) -> None:
    """Le swap de 7,69 points vaut ici pour tous : une seule phrase emploie ces mots, et c'est pour les nier."""
    text = study.compare().text()
    assert "-7.69 (déclaré, non mesuré)" in text
    assert COSTS_NOTE in text.splitlines()
    assert COSTS_NOTE.startswith("Aucun de ces coûts n'est mesuré, certain ni maximal")
    rest = text.replace(COSTS_NOTE, "").replace(SPREAD_NOTE, "").replace("non mesurés", "").replace("non mesuré", "")
    assert not re.search(r"mesuré|certain|maxim|plafond|au pire", rest, re.IGNORECASE)


def test_a_reference_that_claims_a_measure_never_reaches_the_text(study: Study) -> None:
    """Le texte libre d'une source n'est pas recopié : il pourrait dire le contraire de l'étiquette."""
    boast = with_declared_costs(study.base, {"slippage_points": D(4)}, version="1.3.0", source="valeur certaine")
    request = study.variant(boast)
    text = study.compare([*study.cases[:2], (request, clean(study.run(request)))]).text()
    assert "valeur certaine" not in text


def test_the_lowest_gain_is_named(study: Study) -> None:
    found = study.compare()
    lowest = min(min(i.measures.net_realistic, i.measures.net_spread_stress) for i in found.hypotheses)
    (line,) = [line for line in found.text().splitlines() if line.startswith("Gain net le plus bas")]
    assert format(lowest, "f") in line


def test_one_withheld_hypothesis_silences_them_all(study: Study) -> None:
    """Les hypothèses partagent leurs trades : les montants des autres laisseraient approcher ceux qu'on retient."""
    found = study.compare()
    first, *others = found.hypotheses
    hidden = dataclasses.replace(first, measures=dataclasses.replace(first.measures, amounts_withheld=True))
    text = dataclasses.replace(found, hypotheses=(*others, hidden)).text()
    assert AMOUNTS_WITHHELD in text
    assert "Gain net" not in text and "R moyen" not in text
    for item in found.hypotheses:
        assert f"{item.measures.n_trades} trades" in text
        assert format(item.measures.net_realistic, "f") not in text


# --- comparer ce qui est comparable ---------------------------------------------------------------------------------


@pytest.mark.parametrize("count", [1, 2])
def test_the_reference_needs_two_harder_hypotheses(study: Study, count: int) -> None:
    with pytest.raises(CostHypothesesError, match="deux plus défavorables"):
        study.compare(study.cases[:count])


@pytest.mark.parametrize("name", SOFTER)
def test_a_hypothesis_softer_than_the_reference_is_refused(study: Study, name: str) -> None:
    """Un seul coût plus favorable suffit, même si tous les autres sont plus défavorables."""
    harder = changed(study.base, "1.4.0", **HARDER)
    softer = declared(SOFTER[name], f"{DECLARED_COST_MENTION} : {SOURCE}")
    request = study.variant(harder.model_copy(update={name: softer}))
    with pytest.raises(CostHypothesesError, match=f"plus favorable que la référence : {name}"):
        study.compare([study.cases[0], (request, study.cases[1][1])])


def test_an_unlimited_liquidity_is_softer_than_a_bounded_one(study: Study) -> None:
    bounded = study.variant(changed(study.base, "1.5.0", liquidity_lots_per_fill="1"))
    lower = study.variant(changed(study.base, "1.6.0", liquidity_lots_per_fill="0.5"))
    case, other = ((request, clean(study.run(request))) for request in (bounded, lower))
    assert len(study.compare([study.cases[0], case, other]).hypotheses) == 3
    with pytest.raises(CostHypothesesError, match="liquidity_lots_per_fill"):
        study.compare([case, study.cases[1]])
    with pytest.raises(CostHypothesesError, match="liquidity_lots_per_fill"):
        study.compare([other, case])


@pytest.mark.parametrize("minute", ["1260", "1380"])
def test_another_swap_minute_is_neither_harder_nor_softer(study: Study, minute: str) -> None:
    request = study.variant(changed(study.base, "1.7.0", rollover_utc_minute=minute, slippage_points="3"))
    with pytest.raises(CostHypothesesError, match="rollover_utc_minute"):
        study.compare([study.cases[0], (request, study.cases[1][1])])


def test_the_same_costs_twice_are_refused(study: Study) -> None:
    again = study.variant(changed(study.base, "1.8.0", spread_floor_points="20.0"))
    same = study.variant(changed(study.base, "1.9.0", slippage_points="2"))
    for request, kept in ((again, study.cases[:2]), (same, study.cases[:1])):
        with pytest.raises(CostHypothesesError, match="mêmes coûts"):
            study.compare([*kept, (request, clean(study.run(request)))])


@pytest.mark.parametrize(
    "changes",
    [{"seed": 12}, {"family": "autre-famille"}, {"min_sample": 11}, {"strategy_version": "1.0.1"}],
)
def test_anything_else_that_differs_is_refused(study: Study, changes: dict[str, Any]) -> None:
    other = dataclasses.replace(study.reference, spec=study.reference.spec.model_copy(update=changes))
    request = study.variant(changed(study.base, "1.1.0", spread_floor_points="20"), other)
    with pytest.raises(CostHypothesesError, match="autre chose que les coûts"):
        study.compare([study.cases[0], (request, study.cases[1][1])])


@pytest.mark.parametrize(
    "changes",
    [
        {"strategy_config": {"autre": 1}},
        {"sizing": SizingPolicy(initial_capital=D(2000))},
        {"execution_timeframe": "H1"},
        {"declared_xm_costs": True},
        {"strategy_factory": lambda seed: BreakoutWitness(seed, OTHER_BREAKOUT)},
    ],
)
def test_another_execution_is_refused(study: Study, changes: dict[str, Any]) -> None:
    request, report = study.cases[1]
    with pytest.raises(CostHypothesesError, match="autre chose que les coûts"):
        study.compare([study.cases[0], (dataclasses.replace(request, **changes), report)])


def test_another_server_day_is_refused(study: Study) -> None:
    day = ServerDay(
        server_day_id="autre-jour",
        version="1.0.0",
        price_source=study.descriptor.price_source,
        starts=(DayStart(since=datetime(2020, 1, 1, tzinfo=UTC), utc_minute=1320),),
        basis="DECLARED_ASSUMPTION",
        reference="jour fictif de test",
    )
    parameters = changed(study.base, "1.1.0", spread_floor_points="20")
    request = study.variant(parameters, dataclasses.replace(study.reference, server_day=day))
    with pytest.raises(CostHypothesesError, match="autre chose que les coûts"):
        study.compare([study.cases[0], (request, study.cases[1][1])])


def test_another_characteristic_is_refused(study: Study) -> None:
    parameters = changed(study.base, "1.1.0", spread_floor_points="20")
    step = parameters.model_copy(update={"volume_step": declared("0.001", "autre pas")})
    with pytest.raises(CostHypothesesError, match="autre chose que les coûts"):
        study.compare([study.cases[0], (study.variant(step), study.cases[1][1])])


def test_a_report_of_another_request_is_refused(study: Study) -> None:
    (first, _), (_, second) = study.cases[:2]
    with pytest.raises(CostHypothesesError, match="n'est pas celle qui a produit"):
        study.compare([(first, second), *study.cases[1:]])


def test_costs_swapped_after_the_run_are_refused(study: Study) -> None:
    request, report = study.cases[1]
    swapped = dataclasses.replace(request, instruments=study.requests[2].instruments)
    with pytest.raises(CostHypothesesError, match="coûts différents de ceux de l'expérience"):
        study.compare([study.cases[0], (swapped, report)])


def test_another_code_or_a_modified_one_is_refused(study: Study) -> None:
    request, report = study.cases[1]
    code = report.result.reproducibility
    assert code is not None
    moved = with_result(report, reproducibility=code.model_copy(update={"code_ref": "f" * 40}))
    with pytest.raises(CostHypothesesError, match="autre code"):
        study.compare([study.cases[0], (request, moved), study.cases[2]])
    with pytest.raises(CostHypothesesError, match="code modifié"):
        study.compare([study.cases[0], (request, clean(report, dirty=True)), study.cases[2]])


def test_an_interrupted_result_is_refused(study: Study) -> None:
    request, report = study.cases[1]
    with pytest.raises(CostHypothesesError, match="ABORTED"):
        study.compare([study.cases[0], (request, with_result(report, status="ABORTED")), study.cases[2]])


@pytest.mark.parametrize("position", [0, 1])
def test_an_unlabelled_cost_is_refused(study: Study, position: int) -> None:
    bare = declared("20", "supposé")
    parameters = study.requests[position].instruments[SIM_SYMBOL].model_copy(update={"spread_floor_points": bare})
    cases = list(study.cases[:2])
    cases[position] = (study.variant(parameters), cases[position][1])
    with pytest.raises(CostHypothesesError, match="spread_floor_points : référence attendue"):
        study.compare(cases)


@pytest.mark.parametrize(
    "origins",
    [(DataOrigin.EXTERNAL_HISTORICAL,), (DataOrigin.SIMULATED, DataOrigin.EXTERNAL_HISTORICAL)],
)
def test_a_source_that_gate_2_would_accept_is_refused(study: Study, origins: tuple[DataOrigin, ...]) -> None:
    """Un historique externe à coûts déclarés tient le critère de source de la porte 2 : il n'entre pas ici."""
    request, report = study.cases[1]
    with pytest.raises(CostHypothesesError, match="données SIMULATED seulement"):
        study.compare([study.cases[0], (request, with_result(report, data_origins=origins)), study.cases[2]])


# --- aucune hypothèse n'admet une stratégie -------------------------------------------------------------------------


def test_no_hypothesis_ever_admits_a_strategy(study: Study) -> None:
    """Le cas le plus favorable : 180 trades tous gagnants dans chaque hypothèse. Chaque porte reste fermée, et le
    rapport ne porte ni verdict, ni décision, ni moyen de changer un statut."""
    periods = gate2_subperiods(study.calendar, *study.window)
    won = tuple(spread_over(periods, [["1"] * 60] * 3))
    cases = [
        (
            request,
            dataclasses.replace(
                report,
                outcomes={name: dataclasses.replace(o, trades=won) for name, o in report.outcomes.items()},
            ),
        )
        for request, report in study.cases
    ]
    found = study.compare(cases)
    assert found.admissibility == "NOT_ADMISSIBLE"
    names = {name for name in dir(found) if not name.startswith("_")}
    assert names == {"admissibility", "hypotheses", "text"}
    assert "Aucune admission" in found.text()

    for request, report in cases:
        gate = assess_gate2(report, periods)
        assert [c.code for c in gate.criteria if not c.met] == ["G5_DATA_SOURCE"]
        result, identifier = report.result, report.result.experiment_id
        assert result.decision == "INCONCLUSIVE"
        with pytest.raises(ValidationError, match="SIMULATED"):
            type(result).model_validate({**result.model_dump(), "claim": "MARKET", "decision": "SUPPORTED"})
        forged = result.model_copy(update={"decision": "SUPPORTED"})
        assert not has_evidence_prudence(forged)
        assert len(evidence_refusals([identifier], [forged])) == 1
        assert not is_qualification_evidence(request.spec, forged)
        strategy = StrategySpec.model_validate(
            {
                **strategy_data(),
                "strategy_id": request.spec.strategy_id,
                "version": request.spec.strategy_version,
                "parent_version": None,
            }
        )
        refusals = " ".join(candidate_refusals(strategy, [identifier], {identifier: request.spec}, [forged]))
        assert "SIMULATED" in refusals and "aucune confirmation" in refusals and "prudence justifiée" in refusals
        with pytest.raises(ValidationError, match="acte du propriétaire"):
            StrategyStatusChange(
                change_id=result.result_id,
                strategy_id=strategy.strategy_id,
                version=strategy.version,
                from_status=ValidationStatus.LAB_CANDIDATE,
                to_status=ValidationStatus.DEMO_ADMITTED,
                decided_at=result.completed_at,
                decided_by="LAB_AGENT",
                reason="essai fictif",
                evidence_experiment_ids=(identifier,),
            )


@pytest.mark.parametrize("purpose", ["DESCRIPTIVE", "CONFIRMATORY"])
def test_only_an_exploration_is_compared(study: Study, purpose: str) -> None:
    cases = [
        (dataclasses.replace(request, spec=request.spec.model_copy(update={"purpose": purpose})), report)
        for request, report in study.cases
    ]
    with pytest.raises(CostHypothesesError, match="exploration seulement"):
        study.compare(cases)
