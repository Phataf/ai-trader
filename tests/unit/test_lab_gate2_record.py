"""Mesure de la porte 2 gardée dans le résultat du backtest, puis rejugée depuis ses valeurs (ADR 0036, amendement 1,
§ 2). Un verdict écrit n'est jamais cru ; une valeur absente, mal formée ou incohérente est un refus."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from tests.unit.test_lab_backtest_runner import Lab
from tests.unit.test_lab_gate2 import even, spread_over, thirds, with_trades
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import CostScenarioResult, ExperimentResult
from traderia.lab.backtest.gate2 import assess_gate2
from traderia.lab.backtest.gate2_measure import gate2_metrics
from traderia.lab.backtest.metrics import trade_row
from traderia.lab.backtest.runner import BacktestReport
from traderia.lab.registry.gate2_record import (
    GATE2_CRITERIA_VERSION,
    GATE2_KEY,
    gate2_refusals,
    region_text,
    rounded_money,
)
from traderia.lab.validation import TradingCalendar

D = Decimal
START, END = datetime(2022, 1, 3, tzinfo=UTC), datetime(2025, 1, 1, tzinfo=UTC)
REGION = [("2022-01-03T00:00:00Z", "2025-01-01T00:00:00Z")]
NOT_MET = "porte 2 non satisfaite"
VALUES: dict[str, Any] = {
    "criteria_version": GATE2_CRITERIA_VERSION,
    "region": list(REGION[0]),
    "trading_days": 780,
    "n_trades": 150,
    "net_realistic": "30.000000004",
    "net_spread_stress": "10.5",
    "spread_multiplier": "1.5",
    "subperiod_net": ["20.000000004", "15", "-5"],
}


def scenario(name: str, net: Any, multiplier: str) -> CostScenarioResult:
    return CostScenarioResult.model_validate(
        {
            "scenario": name,
            "spread_multiplier": multiplier,
            "cost_markup": "0",
            "n_observations": 150,
            "metrics": {} if net is None else {"net_pnl": net},
        }
    )


def result(
    changes: Mapping[str, Any] | None = None,
    *,
    drop: str | None = None,
    raw: Any = ...,
    origins: tuple[DataOrigin, ...] = (DataOrigin.EXTERNAL_HISTORICAL,),
    metrics: Mapping[str, Any] | None = None,
    realistic: Any = "30.00000000",
    stressed: Any = "10.50000000",
    observed: int = 150,
    multiplier: str = "1.5",
) -> ExperimentResult:
    """Résultat fictif, sans exécution ni barre."""
    values = {**VALUES, **(changes or {})}
    if drop is not None:
        del values[drop]
    return ExperimentResult.model_construct(
        result_id=uuid4(),
        experiment_id=uuid4(),
        status="COMPLETED",
        decision="INCONCLUSIVE",
        completed_at=END,
        n_observations=observed,
        n_unit="TRADES",
        analysis="Résultat fictif.",
        metrics={GATE2_KEY: values if raw is ... else raw, **(metrics or {})},
        cost_scenarios=(
            scenario("REALISTIC", realistic, "1"),
            scenario("SPREAD_STRESS", stressed, multiplier),
        ),
        data_origins=origins,
    )


def nets(first: str, second: str, third: str) -> dict[str, Any]:
    total = format(D(first) + D(second) + D(third), "f")
    return {"changes": {"subperiod_net": [first, second, third], "net_realistic": total}, "realistic": rounded(total)}


def rounded(value: str) -> str:
    return rounded_money(D(value))


# --- écriture ---------------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def base(tmp_path_factory: pytest.TempPathFactory) -> BacktestReport:
    lab = Lab(Path(tmp_path_factory.mktemp("gate2-record")))
    return lab.run(lab.request())


def test_the_result_carries_the_measure_of_its_own_run(base: BacktestReport) -> None:
    """Écrite dans le résultat de l'exécution, avec la région exposée et les valeurs que la porte 2 calcule."""
    written: Any = base.result.metrics[GATE2_KEY]
    gate = assess_gate2(base, thirds(base))
    exposure = base.exposure.model_dump(mode="json")
    assert written["criteria_version"] == GATE2_CRITERIA_VERSION
    assert written["region"] == [exposure["start"], exposure["end"]]
    assert written["n_trades"] == gate.n_trades == base.result.n_observations
    assert D(written["net_realistic"]) == gate.net_realistic
    assert D(written["net_spread_stress"]) == gate.net_spread_stress
    assert D(written["spread_multiplier"]) == gate.spread_multiplier
    assert sum(D(net) for net in written["subperiod_net"]) == gate.net_realistic
    assert 0 < written["trading_days"] <= sum(s.segment.trading_days for s in thirds(base))


def test_the_gains_are_exact_never_rounded(base: BacktestReport) -> None:
    """Des gains plus longs que la précision ordinaire : la somme des tiers égale exactement le total."""
    tiny, large = "0.0000000000000000000000000000000000001", "123456789.123456789"
    report = with_trades(base, spread_over(thirds(base), [[large, tiny], [large], [tiny, large]]))
    written: Any = gate2_metrics(report.outcomes, *_region(base), _calendar(base))[GATE2_KEY]
    exact = "370370367.3703703670000000000000000000000000002"
    assert written["net_realistic"] == exact
    assert written["subperiod_net"][0] == "123456789.1234567890000000000000000000000000001"
    assert "E" not in str(written)


def test_a_region_without_three_days_writes_a_fixed_refusal(base: BacktestReport) -> None:
    """La recherche n'est pas gênée : le résultat s'enregistre, sans mesure, donc sans admission possible."""
    calendar = TradingCalendar(_calendar(base).days[:2])
    written: Any = gate2_metrics(base.outcomes, *_region(base), calendar)[GATE2_KEY]
    assert written == {
        "criteria_version": GATE2_CRITERIA_VERSION,
        "refused": "aucune mesure possible sur la région lue",
    }
    assert gate2_refusals(result(raw=written), REGION) == [NOT_MET]


def _region(report: BacktestReport) -> tuple[datetime, datetime]:
    return report.exposure.start, report.exposure.end


def _calendar(report: BacktestReport) -> TradingCalendar:
    days = {trade.closed_at.date() for trade in spread_over(thirds(report), even(300))}
    return TradingCalendar(tuple(sorted(day for day in days if day.weekday() < 5)))


def test_the_rounding_is_the_one_of_the_journal() -> None:
    """Demi vers le pair, comme le journal des trades et les scénarios."""
    assert (D(rounded("0.000000005")), D(rounded("0.000000015"))) == (D(0), D("0.00000002"))
    assert D(rounded("-0.000000025")) == D("-0.00000002")
    assert trade_row.__globals__["_money"] is rounded_money


def test_the_region_text_is_the_one_of_the_exposure() -> None:
    assert (region_text(START), region_text(END)) == REGION[0]


# --- jugement ---------------------------------------------------------------------------------------------------------


def test_a_coherent_measure_meets_the_gate() -> None:
    assert gate2_refusals(result(), REGION) == []


@pytest.mark.parametrize(
    ("over", "shown"),
    [
        ({**nets("0", "0", "0")}, NOT_MET),  # G1 : gain nul
        ({**nets("10", "10", "-20")}, NOT_MET),  # G1 : gain nul, deux tiers positifs
        ({**nets("1", "1", "-3")}, NOT_MET),
        ({"changes": {"net_spread_stress": "0"}, "stressed": "0.00000000"}, NOT_MET),  # G2 : gain nul
        ({**nets("40", "-5", "-5")}, NOT_MET),  # G3 : un seul tiers positif
        ({**nets("40", "0", "-5")}, NOT_MET),
        ({"changes": {"spread_multiplier": "1.49"}, "multiplier": "1.49"}, NOT_MET),
        ({"changes": {"n_trades": 149}, "observed": 149}, NOT_MET + " (G4)"),
        ({"changes": {"trading_days": 519}}, NOT_MET + " (profondeur)"),
        ({"origins": (DataOrigin.SIMULATED,)}, NOT_MET + " (G5)"),
        ({"origins": (DataOrigin.EXTERNAL_HISTORICAL, DataOrigin.SIMULATED)}, NOT_MET + " (G5)"),
        ({"metrics": {"costs_basis": "DECLARED"}}, NOT_MET + " (G5)"),
        ({"metrics": {"costs_basis": None}}, NOT_MET + " (G5)"),
    ],
)
def test_each_criterion_missed_alone_is_refused(over: dict[str, Any], shown: str) -> None:
    assert gate2_refusals(result(**over), REGION) == [shown]


@pytest.mark.parametrize(
    "over",
    [
        {"changes": {"trading_days": 520}},
        {"changes": {"spread_multiplier": "1.50"}},
        {**nets("0.00000001", "0.00000001", "-0.00000001")},
    ],
)
def test_each_bound_reached_is_accepted(over: dict[str, Any]) -> None:
    assert gate2_refusals(result(**over), REGION) == []


def test_several_missed_criteria_are_named_without_a_gain() -> None:
    over = {**nets("1", "1", "-3"), "observed": 12, "origins": (DataOrigin.SIMULATED,)}
    over["changes"] = {**over["changes"], "n_trades": 12, "trading_days": 3}
    assert gate2_refusals(result(**over), REGION) == [NOT_MET + " (G4, G5, profondeur)"]


@pytest.mark.parametrize("name", sorted(VALUES))
def test_a_missing_value_is_refused(name: str) -> None:
    assert gate2_refusals(result(drop=name), REGION) == [NOT_MET]


@pytest.mark.parametrize("raw", [None, True, 1, "tenue", [], {}, {"all_met": True}])
def test_a_measure_of_another_shape_is_refused_never_an_error(raw: Any) -> None:
    assert gate2_refusals(result(raw=raw), REGION) == [NOT_MET]


def test_a_result_without_the_key_is_refused() -> None:
    bare = result().model_copy(update={"metrics": {}})
    assert gate2_refusals(bare, REGION) == [NOT_MET]


BAD_NUMBERS: list[Any] = [
    None,
    True,
    30,
    30.5,
    "",
    "NaN",
    "Infinity",
    "1e3",
    "+30",
    " 30",
    "30\n",
    "٣٠",
    "30.",
    ".5",
    [],
    {},
    "9" * 16,
]


@pytest.mark.parametrize("bad", BAD_NUMBERS)
@pytest.mark.parametrize("name", ["net_realistic", "net_spread_stress", "spread_multiplier"])
def test_a_malformed_number_is_refused_never_an_error(name: str, bad: Any) -> None:
    assert gate2_refusals(result({name: bad}), REGION) == [NOT_MET]


@pytest.mark.parametrize("bad", BAD_NUMBERS)
def test_a_malformed_third_is_refused_never_an_error(bad: Any) -> None:
    assert gate2_refusals(result({"subperiod_net": ["20.000000004", "15", bad]}), REGION) == [NOT_MET]


@pytest.mark.parametrize("name", ["trading_days", "n_trades"])
@pytest.mark.parametrize("bad", [None, True, "780", 780.0, -1, [], {}])
def test_a_malformed_count_is_refused_never_an_error(name: str, bad: Any) -> None:
    assert gate2_refusals(result({name: bad}), REGION) == [NOT_MET]


@pytest.mark.parametrize(
    "changes",
    [
        {"criteria_version": "0.9.0"},
        {"subperiod_net": ["30.000000004", "0"]},
        {"subperiod_net": ["20.000000004", "15", "-5", "0"]},
        {"subperiod_net": "30.000000004"},
        {"subperiod_net": ["20.000000004", "15", "-5.0000000001"]},  # la somme exacte diffère du total
        {"n_trades": 151},  # différent du nombre d'observations du résultat
        {"verdict": True},  # clé en trop
        {"trading_days": 783},  # plus que les jours du lundi au vendredi de la région
    ],
)
def test_an_incoherent_measure_is_refused(changes: dict[str, Any]) -> None:
    assert gate2_refusals(result(changes), REGION) == [NOT_MET]


def test_every_weekday_of_the_region_may_count() -> None:
    assert gate2_refusals(result({"trading_days": 782}), REGION) == []


@pytest.mark.parametrize(
    "over",
    [
        {"realistic": "30.00000001"},
        {"realistic": None},
        {"realistic": 30},
        {"realistic": "NaN"},
        {"realistic": "3E+1"},
        {"stressed": "10.50000001"},
        {"stressed": None},
        {"multiplier": "2"},
    ],
)
def test_a_value_different_from_its_scenario_is_refused(over: dict[str, Any]) -> None:
    assert gate2_refusals(result(**over), REGION) == [NOT_MET]


@pytest.mark.parametrize("position", [0, 1])
def test_a_missing_scenario_is_refused(position: int) -> None:
    whole = result()
    partial = whole.model_copy(update={"cost_scenarios": (whole.cost_scenarios[position],)})
    assert gate2_refusals(partial, REGION) == [NOT_MET]


def test_a_scenario_written_with_an_exponent_is_read() -> None:
    """Le journal écrit un montant minuscule avec un exposant ; la valeur compte, pas sa forme."""
    over = nets("0.00000001", "0.00000002", "-0.00000001")
    assert over["realistic"] == "2E-8"
    assert gate2_refusals(result(**over), REGION) == []


def test_thirds_whose_rounded_sum_differs_are_accepted() -> None:
    """Chaque tiers arrondi seul perdrait 0,000000004 ; la somme exacte est juste."""
    over = nets("10.000000004", "10.000000004", "10.000000004")
    assert over["realistic"] == "30.00000001"
    assert gate2_refusals(result(**over), REGION) == []


def test_an_exact_loss_that_the_rounding_hides_is_refused() -> None:
    over = nets("0.000000001", "0.000000001", "-0.000000003")
    assert D(over["realistic"]) == 0
    assert gate2_refusals(result(**over), REGION) == [NOT_MET]


@pytest.mark.parametrize(
    ("regions", "changes"),
    [
        ([], {}),  # aucune exposition consignée
        ([("2022-01-04T00:00:00Z", REGION[0][1])], {}),
        ([(REGION[0][0], "2024-12-31T00:00:00Z")], {}),
        ([*REGION, ("2025-02-01T00:00:00Z", "2025-03-01T00:00:00Z")], {}),  # une autre période lue aussi
        (REGION, {"region": [REGION[0][0]]}),
        (REGION, {"region": None}),
        (REGION, {"region": "2022-01-03T00:00:00Z"}),
        ([("n'importe", "quoi")], {"region": ["n'importe", "quoi"]}),
    ],
)
def test_a_region_other_than_the_recorded_exposure_is_refused(
    regions: list[tuple[str, str]], changes: dict[str, Any]
) -> None:
    assert gate2_refusals(result(changes), regions) == [NOT_MET]


@pytest.mark.parametrize(("end", "refused"), [("2025-01-01T00:00:00Z", False), ("2025-01-01T00:00:01Z", True)])
def test_the_region_ends_before_the_period_already_seen(end: str, refused: bool) -> None:
    region = (REGION[0][0], end)
    expected = [NOT_MET + " (profondeur)"] if refused else []
    assert gate2_refusals(result({"region": list(region)}), [region]) == expected


def test_no_reason_ever_shows_an_amount_or_a_verdict_on_a_gain() -> None:
    for over in (
        nets("1234.5", "-9999.25", "1"),
        {"realistic": "77.00000000"},
        {"changes": {"net_spread_stress": "-8"}},
    ):
        (reason,) = gate2_refusals(result(**over), REGION)
        assert reason == NOT_MET and not any(character.isdigit() for character in reason.replace("porte 2", ""))
