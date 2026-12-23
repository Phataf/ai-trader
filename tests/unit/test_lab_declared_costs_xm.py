"""Voie exploratoire à coûts déclarés sur barres lues chez XM (décision du propriétaire, 2026-12-22) : chaque coût est
« déclaré, non mesuré », aucun n'est nul, un swap inconnu est un débit, et aucun résultat n'est admissible. Les barres
sont fictives : l'étiquette XM_DEMO est construite ici pour éprouver ces règles (liste fermée de
``test_xm_label_guard.py``)."""

from __future__ import annotations

import dataclasses
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from tests.lab_backtest_support import repository_root
from tests.unit.test_lab_backtest_xm import (
    HOURLY,
    daily_request,
    declared_slippage,
    measured,
    no_measurement,
    with_strategy,
    xm_lab,
    xm_parameters,
    xm_request,
)
from tests.unit.test_lab_gate2 import even, met, spread_over, thirds, with_trades
from tests.unit.test_lab_histo_report import Reading
from traderia.core.contracts import DataOrigin
from traderia.core.ports import FixedClock
from traderia.lab.backtest import (
    DECLARED_COST_MENTION,
    DECLARED_XM_COST_FIELDS,
    BacktestError,
    BacktestRequest,
    BreakoutWitness,
    DeclaredXmCosts,
    InstrumentParameters,
    InstrumentParametersError,
    Sourced,
    WalkForwardRequest,
    check_parameters_for_origin,
    declared,
    from_declared_costs,
    read_characteristics,
    run_walk_forward_experiment,
)
from traderia.lab.backtest.feed import MarketView
from traderia.lab.backtest.gate2 import assess_gate2
from traderia.lab.backtest.instruments import XmCharacteristics
from traderia.lab.backtest.strategy import Action, BookView
from traderia.lab.registry import conclusion_refusals, has_evidence_prudence, spec_digest
from traderia.lab.validation import WalkForwardScheme, load_validation_config

D = Decimal
XM = DataOrigin.XM_DEMO
SOURCE = "xm-demo-a"
MENTIONS = ["coûts déclarés, non mesurés", "exécution simulée, pas une mesure XM", "non admissible"]
AMOUNTS = {
    "margin_rate": "0.05",
    "spread_floor_points": "30",
    "commission_per_lot_per_side": "4",
    "slippage_points": "5",
    "swap_long_points": "-80",
    "swap_short_points": "-70",
    "rollover_utc_minute": "1320",
}


def assumed(amount: str) -> Sourced:
    return declared(amount, f"{DECLARED_COST_MENTION} : valeur fictive de test")


def declared_costs(**changes: Sourced | str) -> DeclaredXmCosts:
    values: dict[str, Sourced | str] = {name: assumed(amount) for name, amount in AMOUNTS.items()}
    return DeclaredXmCosts.model_validate({"account_ref": SOURCE, "symbol": "XAUUSD", **values, **changes})


def characteristics(**changes: Any) -> XmCharacteristics:
    found = XmCharacteristics(
        account_ref=SOURCE,
        symbol="XAUUSD",
        reference="lecture fictive de test",
        digits=2,
        point=D("0.01"),
        tick_size=D("0.01"),
        tick_value=D("1"),
        contract_size=D("100"),
        volume_min=D("0.01"),
        volume_max=D("50"),
        volume_step=D("0.01"),
        stops_level_points=0,
        swap_mode=1,
        swap_long=D("-50.5"),
        swap_short=D("20"),
        swap_triple_weekday=3,
    )
    return dataclasses.replace(found, **changes)


def build(costs: DeclaredXmCosts | None = None, read: XmCharacteristics | None = None) -> InstrumentParameters:
    return from_declared_costs(
        characteristics() if read is None else read,
        declared_costs() if costs is None else costs,
        parameters_id="xau-declared",
        version="1.0.0",
        price_source=SOURCE,
        account_currency="USD",
    )


def opened(request: BacktestRequest) -> BacktestRequest:
    return dataclasses.replace(request, declared_xm_costs=True)


def purposed(request: BacktestRequest, purpose: str) -> BacktestRequest:
    """La même demande avec un autre but, sa phase et son empreinte recalculées."""
    spec = request.spec.model_copy(update={"purpose": purpose, "spec_sha256": None})
    return dataclasses.replace(
        request,
        spec=spec.model_copy(update={"spec_sha256": spec_digest(spec)}),
        phase="CONFIRMATION" if purpose == "CONFIRMATORY" else "EXPLORATION",
    )


# --- les coûts ------------------------------------------------------------------------------------------------------


def test_every_cost_is_declared_and_every_characteristic_is_read() -> None:
    parameters = build()
    assert set(parameters.declared_fields()) == set(DECLARED_XM_COST_FIELDS) == set(AMOUNTS)
    for name in DECLARED_XM_COST_FIELDS:
        assert parameters.sourced()[name].reference.startswith("déclaré, non mesuré : ")
    read = set(parameters.sourced()) - set(DECLARED_XM_COST_FIELDS)
    assert {parameters.sourced()[name].basis for name in read} == {"XM_SYMBOL_SPEC"}


def test_the_route_is_off_by_default(tmp_path: Path) -> None:
    """Valeur par défaut fixée : fausse. Une demande qui ne dit rien n'ouvre pas la voie, et rien n'est consigné."""
    (found,) = [item for item in dataclasses.fields(BacktestRequest) if item.name == "declared_xm_costs"]
    assert found.default is False
    descriptor, recorder, run = xm_lab(tmp_path)
    silent = xm_request(descriptor, build(), absences={"XAUUSD": no_measurement()})
    assert silent.declared_xm_costs is False
    with pytest.raises(InstrumentParametersError, match="jamais déclarés"):
        run(silent)
    assert recorder.calls == []


def test_declared_costs_stay_refused_unless_the_route_is_asked_for() -> None:
    with pytest.raises(InstrumentParametersError, match="jamais déclarés"):
        check_parameters_for_origin(build(), XM)


@pytest.mark.parametrize("name", DECLARED_XM_COST_FIELDS)
def test_a_missing_cost_is_refused_never_replaced(name: str) -> None:
    values = declared_costs().model_dump()
    del values[name]
    with pytest.raises(ValidationError, match=name):
        DeclaredXmCosts.model_validate(values)


@pytest.mark.parametrize("name", DECLARED_XM_COST_FIELDS)
@pytest.mark.parametrize("reference", ["supposé", "déclaré, non mesuré", "déclaré, non mesuré :  ", "mesuré : relevé"])
def test_a_cost_without_its_mention_and_its_source_is_refused(name: str, reference: str) -> None:
    with pytest.raises(InstrumentParametersError, match=f"{name} : référence attendue"):
        build(declared_costs(**{name: declared(AMOUNTS[name], reference)}))


@pytest.mark.parametrize("name", DECLARED_XM_COST_FIELDS)
@pytest.mark.parametrize("basis", ["XM_MEASURED_COSTS", "XM_SYMBOL_SPEC"])
def test_no_cost_of_the_route_passes_for_a_measurement(name: str, basis: str) -> None:
    item = Sourced.model_validate({"value": AMOUNTS[name], "basis": basis, "reference": "déclaré, non mesuré : test"})
    with pytest.raises(InstrumentParametersError, match=f"{name} : valeur {basis}"):
        build(declared_costs(**{name: item}))


@pytest.mark.parametrize("name", ["spread_floor_points", "commission_per_lot_per_side", "slippage_points"])
def test_an_unknown_cost_is_never_zero(name: str) -> None:
    with pytest.raises(InstrumentParametersError, match=f"{name} : un coût inconnu n'est jamais nul"):
        build(declared_costs(**{name: assumed("0")}))


@pytest.mark.parametrize("name", ["swap_long_points", "swap_short_points"])
@pytest.mark.parametrize("amount", ["0", "0.1", "12"])
def test_an_unknown_swap_is_a_debit_never_zero_nor_a_credit(name: str, amount: str) -> None:
    generous = characteristics(swap_long=D(100), swap_short=D(100))
    with pytest.raises(InstrumentParametersError, match=f"{name} : swap inconnu"):
        build(declared_costs(**{name: assumed(amount)}), generous)


def test_a_declared_debit_is_never_softer_than_the_swap_read_that_day() -> None:
    with pytest.raises(InstrumentParametersError, match="swap_long_points : débit déclaré plus favorable"):
        build(declared_costs(swap_long_points=assumed("-50")))
    assert build(declared_costs(swap_long_points=assumed("-50.5"))).swap_long_points.value == D("-50.5")


@pytest.mark.parametrize(("name", "value"), [("account_ref", "xm-demo-b"), ("symbol", "EURUSD")])
def test_costs_declared_for_another_account_or_symbol_are_refused(name: str, value: str) -> None:
    with pytest.raises(InstrumentParametersError, match=value):
        build(declared_costs(**{name: value}))


@pytest.mark.parametrize("name", ["tick_value", "contract_size", "volume_min", "swap_triple_weekday"])
def test_a_characteristic_is_never_declared_even_on_the_route(name: str) -> None:
    value = build().sourced()[name].value
    changed = build().model_copy(update={name: declared(value, "déclaré, non mesuré : test")})
    with pytest.raises(InstrumentParametersError, match=name):
        check_parameters_for_origin(changed, XM, declared_costs=True)


@pytest.mark.parametrize("origin", [origin for origin in DataOrigin if origin is not XM])
def test_the_route_is_for_demo_bars_only(origin: DataOrigin) -> None:
    with pytest.raises(InstrumentParametersError, match="compte de démo XM seulement"):
        check_parameters_for_origin(build(), origin, declared_costs=True)
    elsewhere = build().model_copy(update={"price_source": "ext-provider"})
    with pytest.raises(InstrumentParametersError, match="compte de démo XM seulement"):
        check_parameters_for_origin(elsewhere, XM, declared_costs=True)


def test_the_route_closes_once_the_costs_are_measured() -> None:
    with pytest.raises(InstrumentParametersError, match="la voie à coûts déclarés est fermée"):
        check_parameters_for_origin(build(), XM, measured=measured(), declared_costs=True)


def test_the_characteristics_of_a_reading_carry_declared_costs(tmp_path: Path) -> None:
    reading = Reading(tmp_path)
    reading.convert()  # écrit le rapport et son manifeste
    report, manifest = tmp_path / "histo-a.json", tmp_path / "manifest.json"
    read = read_characteristics(report, manifest, report_sha256=reading.digest)
    parameters = from_declared_costs(
        read,
        declared_costs(account_ref=read.account_ref, symbol=read.symbol),
        parameters_id="eur-declared",
        version="1.0.0",
        price_source=f"{read.account_ref}-bid",
        account_currency="USD",
    )
    assert set(parameters.declared_fields()) == set(DECLARED_XM_COST_FIELDS)
    assert reading.digest in parameters.tick_value.reference


# --- le résultat ----------------------------------------------------------------------------------------------------


def test_a_backtest_of_the_route_says_what_it_is_and_never_concludes(tmp_path: Path) -> None:
    descriptor, _, run = xm_lab(tmp_path)
    absent = {"XAUUSD": no_measurement()}
    result = run(opened(xm_request(descriptor, build(), absences=absent, claim="MARKET"))).result
    assert result.data_origins == (XM,)
    assert result.n_observations > 0
    assert result.metrics["costs_basis"] == "DECLARED_NOT_MEASURED"
    assert result.metrics["admissibility"] == "NOT_ADMISSIBLE"
    assert result.metrics["mentions"] == MENTIONS
    assert result.metrics["execution_prudence"] == "UNVERIFIED"
    assert result.metrics["execution_costs"] == "PARTIALLY_DECLARED"
    assert all(mention in result.analysis for mention in MENTIONS)
    values = result.metrics["declared_values"]
    assert isinstance(values, list) and len(values) == len(DECLARED_XM_COST_FIELDS)
    assert all("déclaré, non mesuré" in str(value) for value in values)
    for decision in ("SUPPORTED", "NOT_SUPPORTED"):
        assert conclusion_refusals(result.model_copy(update={"decision": decision}))
    assert not has_evidence_prudence(result.model_copy(update={"decision": "SUPPORTED"}))


def test_the_route_is_refused_before_any_reading(tmp_path: Path) -> None:
    descriptor, recorder, run = xm_lab(tmp_path)
    absent = {"XAUUSD": no_measurement()}
    with pytest.raises(InstrumentParametersError, match="jamais déclarés"):
        run(xm_request(descriptor, build(), absences=absent))
    with pytest.raises(BacktestError, match="le silence ne vaut pas absence de mesure"):
        run(opened(xm_request(descriptor, build())))
    with pytest.raises(InstrumentParametersError, match="est fermée"):
        run(opened(xm_request(descriptor, build(), {"XAUUSD": measured()})))
    with pytest.raises(InstrumentParametersError, match="chaque coût y est déclaré"):
        run(opened(xm_request(descriptor, declared_slippage(), absences=absent)))
    assert recorder.calls == []


@pytest.mark.parametrize("purpose", ["DESCRIPTIVE", "PROSPECTIVE", "CONFIRMATORY"])
def test_the_route_only_explores(tmp_path: Path, purpose: str) -> None:
    descriptor, recorder, run = xm_lab(tmp_path)
    request = opened(xm_request(descriptor, build(), absences={"XAUUSD": no_measurement()}))
    with pytest.raises(BacktestError, match=r"exploration seulement|jamais une qualification prospective"):
        run(purposed(request, purpose))
    assert recorder.calls == []


def test_a_result_outside_the_route_is_unchanged(tmp_path: Path) -> None:
    descriptor, _, run = xm_lab(tmp_path)
    result = run(xm_request(descriptor, xm_parameters())).result
    assert not {"costs_basis", "admissibility", "mentions"} & set(result.metrics)
    assert not any(mention in result.analysis for mention in MENTIONS)


def test_an_interrupted_run_of_the_route_carries_its_mentions(tmp_path: Path) -> None:
    descriptor, recorder, run = xm_lab(tmp_path)
    request = opened(xm_request(descriptor, build(), absences={"XAUUSD": no_measurement()}))

    class Broken(BreakoutWitness):
        def on_bar(self, view: MarketView, book: BookView) -> Sequence[Action]:
            raise RuntimeError("panne fictive")

    with pytest.raises(RuntimeError, match="panne fictive"):
        run(dataclasses.replace(request, strategy_factory=lambda seed: Broken(seed, HOURLY)))
    result, _ = recorder.results[-1]
    assert result.status == "ABORTED"
    assert result.metrics["costs_basis"] == "DECLARED_NOT_MEASURED"
    assert result.metrics["mentions"] == MENTIONS


def test_a_walk_forward_of_the_route_carries_its_mentions(tmp_path: Path) -> None:
    registered = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    descriptor, recorder, _ = xm_lab(tmp_path)
    base = with_strategy(daily_request(descriptor, None), HOURLY)
    route = xm_request(descriptor, build(), absences={"XAUUSD": no_measurement()}, claim="MARKET")
    spec = base.spec.model_copy(
        update={"registered_at": registered, "cost_assumptions": route.spec.cost_assumptions, "spec_sha256": None}
    )
    backtest = dataclasses.replace(
        base,
        spec=spec.model_copy(update={"spec_sha256": spec_digest(spec)}),
        instruments=route.instruments,
        xm_measurements={},
        xm_measurement_absences=route.xm_measurement_absences,
        declared_xm_costs=True,
    )
    report = run_walk_forward_experiment(
        WalkForwardRequest(
            backtest=backtest,
            scheme=WalkForwardScheme(
                mode="ANCHORED", train_trading_days=8, test_trading_days=5, embargo_trading_days=1
            ),
        ),
        recorder=recorder,
        catalog=recorder.catalog,
        clock=FixedClock(registered + timedelta(hours=1)),
        repository=repository_root(),
        bound=load_validation_config().for_registration(registered),
        prior_exposures=[],
        family_experiment_ids=[],
        equivalences=recorder.index,
    )
    assert report.result.metrics["costs_basis"] == "DECLARED_NOT_MEASURED"
    assert report.result.metrics["mentions"] == MENTIONS
    assert all(mention in report.result.analysis for mention in MENTIONS)
    assert report.execution_prudence == "UNVERIFIED"
    assert not has_evidence_prudence(report.result)


def test_gate_two_is_never_met_whatever_the_gains(tmp_path: Path) -> None:
    """Les mêmes trades, tous gagnants : seule la nature des coûts change le constat."""
    descriptor, _, run = xm_lab(tmp_path)
    route = run(opened(xm_request(descriptor, build(), absences={"XAUUSD": no_measurement()})))
    measured_costs = run(xm_request(descriptor, xm_parameters()))
    for report, expected in ((measured_costs, True), (route, False)):
        subperiods = thirds(report)
        gate = assess_gate2(with_trades(report, spread_over(subperiods, even(150))), subperiods)
        assert gate.all_met is expected
        assert met(gate) == {**dict.fromkeys(met(gate), True), "G5_DATA_SOURCE": expected}
        assert ("coûts déclarés, non mesurés" in gate.text()) is not expected
