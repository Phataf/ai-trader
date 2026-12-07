"""Paramètres d'instrument du backtest (plan 2.3, condition 2) et scénarios de coûts : valeurs sourcées, hypothèses
déclarées jamais présentées comme des observations, empreinte comprise dans la spécification, planchers des scénarios
majorés."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from tests.lab_backtest_support import fx_parameters, parameters
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.enums import Weekday
from traderia.core.contracts.lab import CostStress
from traderia.lab.backtest import (
    GROSS,
    REALISTIC,
    InstrumentParametersError,
    Sourced,
    check_parameters_for_origin,
    cost_assumptions_text,
    declared,
    prudence_issues,
    scenarios,
)

D = Decimal


def test_every_value_is_sourced_and_declared_assumptions_are_listed() -> None:
    instrument = fx_parameters("sim-test")
    assert set(instrument.declared_fields()) == set(instrument.sourced())
    assert all(item.reference for item in instrument.sourced().values())
    assert instrument.money_per_price_unit == D(100000)
    assert instrument.triple_weekday is Weekday.WEDNESDAY


@pytest.mark.parametrize(
    "changes",
    [
        {"tick_size": "0"},
        {"volume_min": "5", "volume_max": "1"},
        {"margin_rate": "1.5"},
        {"spread_floor_points": "-1"},
        {"slippage_points": "0.5"},
        {"rollover_utc_minute": "1440"},
        {"swap_triple_weekday": "7"},
        {"liquidity_lots_per_fill": "0"},
    ],
)
def test_incoherent_parameters_are_refused(changes: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        parameters(**changes)


def test_a_value_without_reference_is_refused() -> None:
    with pytest.raises(ValidationError):
        Sourced(value=D(1), basis="DECLARED_ASSUMPTION", reference="")


def test_the_fingerprint_changes_with_any_value_and_enters_cost_assumptions() -> None:
    base = fx_parameters("sim-test")
    wider = fx_parameters("sim-test", spread_floor_points=declared("11", "plancher plus prudent"))
    assert base.sha256() != wider.sha256()
    text = cost_assumptions_text([base])
    assert base.sha256() in text and "simfx-technical@1.0.0" in text
    assert cost_assumptions_text([wider]) != text
    with pytest.raises(InstrumentParametersError):
        cost_assumptions_text([])


def test_declared_assumptions_are_refused_on_xm_price_sources_whatever_the_label() -> None:
    disguised = fx_parameters("xm-demo-eurusd")  # valeurs déclarées pour une source xm-… : refusé
    with pytest.raises(InstrumentParametersError, match="jamais déclarés"):
        check_parameters_for_origin(disguised, DataOrigin.SIMULATED)
    check_parameters_for_origin(fx_parameters("sim-test"), DataOrigin.SIMULATED)
    check_parameters_for_origin(fx_parameters("ext-provider"), DataOrigin.EXTERNAL_HISTORICAL)


def test_prudence_against_a_measured_reference() -> None:
    measured = fx_parameters(
        "xm-demo-ref",
        spread_floor_points=Sourced(value=D(14), basis="XM_MEASURED_COSTS", reference="mesure de démo"),
        swap_long_points=Sourced(value=D(-7), basis="XM_SYMBOL_SPEC", reference="SymbolSpec"),
        liquidity_lots_per_fill=Sourced(value=D(5), basis="XM_MEASURED_COSTS", reference="mesure de démo"),
    )
    issues = prudence_issues(fx_parameters("sim-test"), measured)
    assert any(issue.startswith("spread_floor_points") for issue in issues)  # 10 < 14 mesurés
    assert any(issue.startswith("swap_long_points") for issue in issues)  # -5 plus favorable que -7
    assert any(issue.startswith("liquidity_lots_per_fill") for issue in issues)
    prudent = fx_parameters(
        "sim-test",
        spread_floor_points=declared("15", "au moins la mesure"),
        swap_long_points=declared("-7", "au moins la mesure"),
        liquidity_lots_per_fill=declared("5", "au plus la mesure"),
    )
    assert prudence_issues(prudent, measured) == []


def test_scenarios_follow_the_contract_floors_and_gross_has_no_cost() -> None:
    names = [s.name for s in scenarios(CostStress())]
    assert names == ["GROSS", "REALISTIC", "SPREAD_STRESS", "COST_MARKUP", "COMBINED_STRESS"]
    instrument = fx_parameters("sim-test")
    combined = scenarios(CostStress())[-1]
    assert combined.spread_points(instrument, 20) == D(20) * D("1.5") * D("1.25")
    assert combined.spread_points(instrument, 4) == D(10) * D("1.5") * D("1.25")  # plancher déclaré
    assert REALISTIC.spread_points(instrument, 20) == 20
    assert (GROSS.spread_points(instrument, 20), GROSS.commission(instrument, D(1)), GROSS.swap(D(-1))) == (
        D(0),
        D(0),
        D(0),
    )
    assert combined.swap(D(-4)) == D(-5) and combined.swap(D(4)) == D(3)
    with pytest.raises(ValidationError):
        CostStress(spread_multiplier=D("1.2"))
