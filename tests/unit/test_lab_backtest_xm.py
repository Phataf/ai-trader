"""Backtest sur historique XM (plan 2.3, condition 2 ; ADR 0034 § 4 précisée) : caractéristiques tirées de la
``SymbolSpec`` ``XM_DEMO``, coûts mesurés, hypothèses déclarées refusées ; le résultat garde la provenance des données
de marché (``XM_DEMO``) et déclare l'exécution simulée. Les données sont fictives : l'étiquette XM_DEMO est construite
ici pour éprouver ces règles (liste fermée de ``test_xm_label_guard.py``)."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from pydantic import ValidationError

from tests.factories import symbol_spec
from tests.lab_backtest_support import (
    CLOCK_START,
    MONDAY,
    MemoryRecorder,
    backtest_spec,
    fx_parameters,
    repository_root,
)
from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.lab import DataQualityReport, DatasetDescriptor, dataset_content_digest, quality_verdict
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.lab.backtest import (
    EXECUTION_KIND,
    BacktestReport,
    BacktestRequest,
    BreakoutParameters,
    BreakoutWitness,
    InstrumentParameters,
    InstrumentParametersError,
    MeasuredXmCosts,
    SizingPolicy,
    Sourced,
    check_parameters_for_origin,
    from_symbol_spec,
    run_backtest_experiment,
)
from traderia.lab.data import DEFAULT_THRESHOLDS, DatasetCatalog, check_bars, generate_bars
from traderia.lab.data.catalog import snapshot_files, write_bar_snapshot
from traderia.lab.data.simulated import SimulationParameters, VolatilityRegime
from traderia.lab.registry import InstrumentEquivalence

D = Decimal
XM = DataOrigin.XM_DEMO
SOURCE = "xm-demo-a"


def measured(**changes: Sourced) -> MeasuredXmCosts:
    def value(amount: str) -> Sourced:
        return Sourced(value=D(amount), basis="XM_MEASURED_COSTS", reference="mesure fictive de test")

    values = {
        "margin_rate": value("0.01"),
        "spread_floor_points": value("20"),
        "commission_per_lot_per_side": value("0"),
        "slippage_points": value("3"),
        "rollover_utc_minute": value("1320"),
    }
    return MeasuredXmCosts.model_validate({**values, **changes})


def xm_parameters(symbol: str = "XAUUSD") -> InstrumentParameters:
    spec = symbol_spec(data_origin=XM, symbol=symbol)
    return from_symbol_spec(
        spec, measured(), parameters_id="xau-xm-demo", version="1.0.0", price_source=SOURCE, account_currency="USD"
    )


def test_parameters_come_from_the_xm_symbol_spec_and_measurements() -> None:
    parameters = xm_parameters()
    assert parameters.declared_fields() == ()
    assert parameters.tick_value.basis == "XM_SYMBOL_SPEC" and "XAUUSD" in parameters.tick_value.reference
    assert parameters.swap_long_points.value == D("-50.5")
    assert parameters.swap_triple_weekday.value == 3  # mercredi, numérotation MT5
    assert parameters.spread_floor_points.basis == "XM_MEASURED_COSTS"
    check_parameters_for_origin(parameters, XM)


def test_declared_values_are_refused_on_xm_history() -> None:
    with pytest.raises(InstrumentParametersError, match="jamais déclarés"):
        check_parameters_for_origin(fx_parameters("sim-test"), XM)
    one_assumption = xm_parameters().model_copy(
        update={"slippage_points": Sourced(value=D(1), basis="DECLARED_ASSUMPTION", reference="supposé")}
    )
    with pytest.raises(InstrumentParametersError, match="slippage_points"):
        check_parameters_for_origin(one_assumption, XM)
    measured_contract = xm_parameters().model_copy(
        update={"tick_value": Sourced(value=D(1), basis="XM_MEASURED_COSTS", reference="mesure")}
    )
    with pytest.raises(InstrumentParametersError, match="SymbolSpec"):
        check_parameters_for_origin(measured_contract, XM)


def test_from_symbol_spec_refuses_other_origins_swap_modes_and_sources() -> None:
    with pytest.raises(InstrumentParametersError, match="XM_DEMO"):
        from_symbol_spec(
            symbol_spec(), measured(), parameters_id="x-p", version="1.0.0", price_source=SOURCE, account_currency="USD"
        )
    with pytest.raises(InstrumentParametersError, match="swap"):
        from_symbol_spec(
            symbol_spec(data_origin=XM, swap_mode=2),
            measured(),
            parameters_id="x-p",
            version="1.0.0",
            price_source=SOURCE,
            account_currency="USD",
        )
    with pytest.raises(InstrumentParametersError, match="xm-demo"):
        from_symbol_spec(
            symbol_spec(data_origin=XM),
            measured(),
            parameters_id="x-p",
            version="1.0.0",
            price_source="sim-x",
            account_currency="USD",
        )
    with pytest.raises(ValidationError, match="XM_MEASURED_COSTS"):
        measured(slippage_points=Sourced(value=D(1), basis="DECLARED_ASSUMPTION", reference="supposé"))


def xm_dataset(catalog: DatasetCatalog) -> DatasetDescriptor:
    """Jeu de barres fictives étiquetées XM_DEMO, rangé comme le serait une collecte du chantier 1."""
    params = SimulationParameters(
        symbol="XAUUSD",
        timeframe="H1",
        start=MONDAY,
        bars=1200,
        initial_price=D("2000.00"),
        digits=2,
        spread_points=25,
        regimes=(VolatilityRegime(label="gold", annual_volatility=0.15, annual_drift=0.4, mean_duration_bars=100),),
    )
    bars = [
        Bar.model_validate({**b.model_dump(), "account_ref": SOURCE, "data_origin": XM})
        for b in generate_bars(params, seed=4)
    ]
    data_root = catalog.prepare("xm-demo-xau-h1", "1.0.0")
    files = snapshot_files(data_root, write_bar_snapshot(data_root, bars, ingested_at=CLOCK_START))
    descriptor = DatasetDescriptor(
        dataset_id="xm-demo-xau-h1",
        version="1.0.0",
        title="barres fictives étiquetées XM_DEMO (test)",
        data_origin=XM,
        kind="BARS",
        symbols=("XAUUSD",),
        timeframe="H1",
        period_start=bars[0].open_time_utc,
        period_end=bars[-1].open_time_utc + timedelta(hours=1),
        acquired_at=CLOCK_START,
        adapter="test-fixture",
        adapter_version="1.0.0",
        source_ref="données fictives",
        account_ref=SOURCE,
        price_source=SOURCE,
        time_basis="UTC",
        files=files,
        row_count=len(bars),
        content_sha256=dataset_content_digest(files),
    )
    findings = check_bars(
        bars, symbol="XAUUSD", timeframe="H1", has_spread=True, has_volume=True, thresholds=DEFAULT_THRESHOLDS
    )
    report = DataQualityReport(
        report_id=uuid7(),
        dataset_id=descriptor.dataset_id,
        dataset_version=descriptor.version,
        content_sha256=descriptor.content_sha256,
        data_origin=XM,
        checked_at=CLOCK_START,
        checker_version="1.0.0",
        rows_checked=len(bars),
        thresholds=DEFAULT_THRESHOLDS.as_dict(),
        findings=tuple(findings),
        verdict=quality_verdict(findings),
    )
    catalog.register(descriptor, report)
    return descriptor


def xm_request(descriptor: DatasetDescriptor, parameters: InstrumentParameters) -> BacktestRequest:
    breakout = BreakoutParameters(timeframe="H1", lookback=12, target_ranges=D(2))
    return BacktestRequest(
        spec=backtest_spec(descriptor, [parameters], strategy_id=BreakoutWitness.name, data_origins=(XM,)),
        strategy_factory=lambda seed: BreakoutWitness(seed, breakout),
        strategy_config=breakout.as_config(),
        instruments={"XAUUSD": parameters},
        execution_timeframe="H1",
        sizing=SizingPolicy(initial_capital=D(1000)),
    )


def test_a_backtest_on_xm_history_keeps_xm_market_data_origin_and_declares_simulated_execution(tmp_path: Path) -> None:
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor = xm_dataset(catalog)
    gold = InstrumentEquivalence(
        price_source=SOURCE,
        symbol="XAUUSD",
        revision=1,
        underlying="metal:XAU/USD",
        declared_by="LAB_AGENT",
        declared_at=CLOCK_START,
        evidence_kind="SYMBOL_SPEC",
        evidence_ref="SymbolSpec fictive de test",
        evidence_fields={"currency_base": "XAU", "currency_profit": "USD"},
        justification="or contre dollar, d'après les devises de la spécification",
    )
    recorder = MemoryRecorder(catalog, [gold])

    def run(request: BacktestRequest) -> BacktestReport:
        return run_backtest_experiment(
            request,
            recorder=recorder,
            catalog=catalog,
            clock=FixedClock(CLOCK_START),
            repository=repository_root(),
            journal_root=tmp_path / "journals",
        )

    report = run(xm_request(descriptor, xm_parameters()))
    assert report.result.data_origins == (XM,)  # provenance des données de marché, jamais SIMULATED
    assert report.result.metrics["execution_kind"] == EXECUTION_KIND
    assert report.exposure.data_origins == (XM,)
    assert report.result.n_observations > 0
    with pytest.raises(InstrumentParametersError, match="jamais déclarés"):
        run(xm_request(descriptor, fx_parameters(SOURCE, symbol="XAUUSD")))
