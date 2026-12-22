"""Backtest sur historique XM (plan 2.3, condition 2 précisée par la coordination le 2026-12-07 ; ADR 0034 § 4
précisée) : caractéristiques tirées de la ``SymbolSpec`` ``XM_DEMO`` et coûts mesurés sans repli déclaré ; seules les
valeurs d'exécution (glissement, liquidité) peuvent être déclarées, jamais plus favorables que la dernière mesure, et le
résultat est alors ``PARTIALLY_DECLARED`` ; le résultat garde la provenance des données
de marché (``XM_DEMO``) et déclare l'exécution simulée. Les données sont fictives : l'étiquette XM_DEMO est construite
ici pour éprouver ces règles (liste fermée de ``test_xm_label_guard.py``)."""

from __future__ import annotations

import dataclasses
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest
from pydantic import ValidationError
from sqlalchemy import Engine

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
from traderia.core.contracts.lab import (
    Claim,
    DataQualityReport,
    DatasetDescriptor,
    DatasetLicence,
    GeneratorSpec,
    dataset_content_digest,
    quality_verdict,
)
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.lab.backtest import (
    EXECUTION_KIND,
    ROLLOVER_RULE_ADOPTED_AT,
    BacktestError,
    BacktestReport,
    BacktestRequest,
    BreakoutParameters,
    BreakoutWitness,
    InstrumentParameters,
    InstrumentParametersError,
    MeasuredXmCosts,
    NoXmMeasurement,
    SizingPolicy,
    Sourced,
    WalkForwardReport,
    WalkForwardRequest,
    check_parameters_for_origin,
    cost_assumptions_text,
    declared,
    execution_costs_status,
    from_symbol_spec,
    market_evidence,
    run_backtest_experiment,
    run_walk_forward_experiment,
)
from traderia.lab.backtest.feed import MarketView
from traderia.lab.backtest.runner import server_day_measured
from traderia.lab.backtest.strategy import Action, BookView
from traderia.lab.data import (
    CHECKER_VERSION,
    DEFAULT_THRESHOLDS,
    DatasetCatalog,
    check_bars,
    generate_bars,
    open_defects,
)
from traderia.lab.data.catalog import snapshot_files, write_bar_snapshot
from traderia.lab.data.simulated import SimulationParameters, VolatilityRegime
from traderia.lab.registry import (
    UTC_MIDNIGHT,
    DataExposure,
    DayStart,
    EquivalenceIndex,
    InstrumentEquivalence,
    InstrumentRef,
    LabRegistryError,
    PgLabRegistry,
    ServerDay,
    conclusion_refusals,
    has_evidence_prudence,
    spec_digest,
)
from traderia.lab.validation import ValidationRuleError, WalkForwardScheme, load_validation_config

D = Decimal
XM = DataOrigin.XM_DEMO
SOURCE = "xm-demo-a"


def measured(**changes: Sourced | str) -> MeasuredXmCosts:
    def value(amount: str) -> Sourced:
        return Sourced(value=D(amount), basis="XM_MEASURED_COSTS", reference="mesure fictive de test")

    values: dict[str, Sourced | str] = {
        "account_ref": SOURCE,
        "symbol": "XAUUSD",
        "margin_rate": value("0.01"),
        "spread_floor_points": value("20"),
        "commission_per_lot_per_side": value("0"),
        "slippage_points": value("3"),
        "rollover_utc_minute": value("1320"),
    }
    return MeasuredXmCosts.model_validate({**values, **changes})


def xm_parameters(
    symbol: str = "XAUUSD", costs: MeasuredXmCosts | None = None, **assumptions: Sourced
) -> InstrumentParameters:
    spec = symbol_spec(data_origin=XM, symbol=symbol)
    return from_symbol_spec(
        spec,
        measured() if costs is None else costs,
        parameters_id="xau-xm-demo",
        version="1.0.0",
        price_source=SOURCE,
        account_currency="USD",
        execution_assumptions=assumptions,
    )


def unmeasured_slippage() -> MeasuredXmCosts:
    """Mesures de démo sans glissement : aucune campagne d'ordres n'a encore eu lieu."""
    return measured().model_copy(update={"slippage_points": None})


def test_parameters_come_from_the_xm_symbol_spec_and_measurements() -> None:
    parameters = xm_parameters()
    assert parameters.declared_fields() == ()
    assert parameters.tick_value.basis == "XM_SYMBOL_SPEC" and "XAUUSD" in parameters.tick_value.reference
    assert parameters.swap_long_points.value == D("-50.5")
    assert parameters.swap_triple_weekday.value == 3  # mercredi, numérotation MT5
    assert parameters.spread_floor_points.basis == "XM_MEASURED_COSTS"
    check_parameters_for_origin(parameters, XM)


def test_declared_costs_are_refused_on_xm_history() -> None:
    with pytest.raises(InstrumentParametersError, match="jamais déclarés"):
        check_parameters_for_origin(fx_parameters("sim-test"), XM)
    declared_commission = xm_parameters().model_copy(
        update={"commission_per_lot_per_side": declared(0, "commission supposée nulle")}
    )
    with pytest.raises(InstrumentParametersError, match="commission_per_lot_per_side"):
        check_parameters_for_origin(declared_commission, XM)
    for name in ("margin_rate", "spread_floor_points", "rollover_utc_minute", "swap_long_points", "volume_step"):
        item = getattr(xm_parameters(), name)
        changed = xm_parameters().model_copy(update={name: declared(item.value, "supposé")})
        with pytest.raises(InstrumentParametersError, match=name):
            check_parameters_for_origin(changed, XM)
    measured_contract = xm_parameters().model_copy(
        update={"tick_value": Sourced(value=D(1), basis="XM_MEASURED_COSTS", reference="mesure")}
    )
    with pytest.raises(InstrumentParametersError, match="SymbolSpec"):
        check_parameters_for_origin(measured_contract, XM)


def test_a_declared_slippage_is_allowed_while_no_measurement_exists() -> None:
    parameters = xm_parameters(costs=unmeasured_slippage(), slippage_points=declared(5, "hypothèse prudente v1"))
    assert parameters.declared_fields() == ("slippage_points",)
    check_parameters_for_origin(parameters, XM)
    check_parameters_for_origin(parameters, XM, measured=unmeasured_slippage())
    assert execution_costs_status([parameters]) == "PARTIALLY_DECLARED"
    assert execution_costs_status([xm_parameters()]) == "MEASURED"
    assert execution_costs_status([fx_parameters("sim-test")]) == "DECLARED"
    with pytest.raises(InstrumentParametersError, match="jamais deviné"):
        xm_parameters(costs=unmeasured_slippage())


def test_a_declared_execution_value_less_prudent_than_the_measurement_is_refused() -> None:
    bolder = xm_parameters(costs=unmeasured_slippage(), slippage_points=declared(1, "hypothèse v1"))
    check_parameters_for_origin(bolder, XM)  # aucune mesure : admise
    with pytest.raises(InstrumentParametersError, match="slippage_points : 1 < mesure XM 3"):
        check_parameters_for_origin(bolder, XM, measured=measured())
    with pytest.raises(InstrumentParametersError, match="slippage_points"):
        xm_parameters(slippage_points=declared(1, "hypothèse v1"))  # la mesure existe déjà
    prudent = xm_parameters(slippage_points=declared(4, "hypothèse plus prudente que la mesure"))
    check_parameters_for_origin(prudent, XM, measured=measured())
    bounded = measured(liquidity_lots_per_fill=Sourced(value=D(2), basis="XM_MEASURED_COSTS", reference="mesure"))
    with pytest.raises(InstrumentParametersError, match="illimitée"):
        check_parameters_for_origin(xm_parameters(), XM, measured=bounded)
    deeper = xm_parameters(liquidity_lots_per_fill=declared(3, "supposée"))
    with pytest.raises(InstrumentParametersError, match="liquidity_lots_per_fill : 3 > mesure XM 2"):
        check_parameters_for_origin(deeper, XM, measured=bounded)


def test_only_declared_execution_values_enter_from_symbol_spec() -> None:
    with pytest.raises(InstrumentParametersError, match="commission_per_lot_per_side"):
        xm_parameters(commission_per_lot_per_side=declared(0, "supposée"))
    with pytest.raises(InstrumentParametersError, match="hypothèses déclarées seulement"):
        xm_parameters(slippage_points=Sourced(value=D(5), basis="XM_MEASURED_COSTS", reference="mesure"))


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
        measured(slippage_points=declared(1, "supposé"))


def test_the_reference_names_the_account_never_the_server() -> None:
    server = symbol_spec().server
    references = {item.reference for item in xm_parameters().sourced().values()}
    assert not any(server in reference for reference in references)
    assert all(SOURCE in reference for reference in references if reference.startswith("SymbolSpec"))


@pytest.mark.parametrize(("name", "value"), [("account_ref", "xm-demo-b"), ("symbol", "EURUSD")])
def test_costs_measured_elsewhere_are_refused(name: str, value: str) -> None:
    elsewhere = measured(**{name: value})
    with pytest.raises(InstrumentParametersError, match=value):
        xm_parameters(costs=elsewhere)
    with pytest.raises(InstrumentParametersError, match=value):
        check_parameters_for_origin(xm_parameters(), XM, measured=elsewhere)


@pytest.mark.parametrize("account", ["sim-fake", "xm-real-a"])
def test_measured_costs_belong_to_a_demo_account(account: str) -> None:
    with pytest.raises(ValidationError, match="compte de démo"):
        measured(account_ref=account)


@pytest.mark.parametrize(("source", "admitted"), [("xm-demo-a-bid", True), ("xm-demo-ab", False)])
def test_the_price_source_is_that_of_the_account(source: str, admitted: bool) -> None:
    parameters = xm_parameters().model_copy(update={"price_source": source})
    if admitted:
        check_parameters_for_origin(parameters, XM, measured=measured())
        return
    with pytest.raises(InstrumentParametersError, match=source):
        check_parameters_for_origin(parameters, XM, measured=measured())


FICTITIOUS_LICENCE = DatasetLicence(
    licence="licence fictive de test",
    evidence="aucun fichier réel : barres générées par le test",
    checked_at=CLOCK_START,
    checked_by="OWNER",
    research_use=True,
    storage=True,
)


def xm_dataset(
    catalog: DatasetCatalog,
    origin: DataOrigin = XM,
    source: str = SOURCE,
    keep: Callable[[datetime], bool] = lambda _: True,
) -> DatasetDescriptor:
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
        Bar.model_validate({**b.model_dump(), "account_ref": source, "data_origin": origin})
        for b in generate_bars(params, seed=4)
        if keep(b.open_time_utc)
    ]
    data_root = catalog.prepare("xm-demo-xau-h1", "1.0.0")
    files = snapshot_files(data_root, write_bar_snapshot(data_root, bars, ingested_at=CLOCK_START))
    descriptor = DatasetDescriptor(
        dataset_id="xm-demo-xau-h1",
        version="1.0.0",
        title="barres fictives étiquetées XM_DEMO (test)",
        data_origin=origin,
        kind="BARS",
        symbols=("XAUUSD",),
        timeframe="H1",
        period_start=bars[0].open_time_utc,
        period_end=bars[-1].open_time_utc + timedelta(hours=1),
        acquired_at=CLOCK_START,
        adapter="test-fixture",
        adapter_version="1.0.0",
        source_ref="données fictives",
        account_ref=source,
        price_source=source,
        time_basis="UTC",
        files=files,
        licence=FICTITIOUS_LICENCE if origin is DataOrigin.EXTERNAL_HISTORICAL else None,
        generator=GeneratorSpec(generator="test-fixture", generator_version="1.0.0", seed=4, parameters={})
        if origin is DataOrigin.SIMULATED
        else None,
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
        data_origin=origin,
        checked_at=CLOCK_START,
        checker_version=CHECKER_VERSION,
        rows_checked=len(bars),
        thresholds=DEFAULT_THRESHOLDS.as_dict(),
        findings=tuple(findings),
        verdict=quality_verdict(findings),
    )
    catalog.register(descriptor, report)
    return descriptor


def xm_request(
    descriptor: DatasetDescriptor,
    parameters: InstrumentParameters,
    measurements: dict[str, MeasuredXmCosts] | None = None,
    absences: dict[str, NoXmMeasurement] | None = None,
    *,
    claim: Claim = "TECHNICAL",
    day: ServerDay = UTC_MIDNIGHT,
) -> BacktestRequest:
    breakout = BreakoutParameters(timeframe="H1", lookback=12, target_ranges=D(2))
    return BacktestRequest(
        spec=backtest_spec(
            descriptor,
            [parameters],
            strategy_id=BreakoutWitness.name,
            data_origins=(XM,),
            claim=claim,
            cost_assumptions=cost_assumptions_text([parameters], day),
        ),
        strategy_factory=lambda seed: BreakoutWitness(seed, breakout),
        strategy_config=breakout.as_config(),
        instruments={"XAUUSD": parameters},
        execution_timeframe="H1",
        sizing=SizingPolicy(initial_capital=D(1000)),
        xm_measurements=measurements or {},
        xm_measurement_absences=absences or {},
        server_day=day,
    )


def no_measurement(symbol: str = "XAUUSD", consulted_at_hours: int = -1) -> NoXmMeasurement:
    return NoXmMeasurement(
        symbol=symbol,
        consulted_source="mesures de coûts du chantier 1, version 0 (aucune table publiée)",
        consulted_at=CLOCK_START + timedelta(hours=consulted_at_hours),
    )


Runner = Callable[[BacktestRequest], BacktestReport]


def xm_lab(
    tmp_path: Path,
    origin: DataOrigin = XM,
    source: str = SOURCE,
    keep: Callable[[datetime], bool] = lambda _: True,
) -> tuple[DatasetDescriptor, MemoryRecorder, Runner]:
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor = xm_dataset(catalog, origin, source, keep)
    gold = InstrumentEquivalence(
        price_source=source,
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

    return descriptor, recorder, run


def declared_slippage(points: int = 5) -> InstrumentParameters:
    return xm_parameters(costs=unmeasured_slippage(), slippage_points=declared(points, "hypothèse prudente v1"))


def test_a_backtest_on_xm_history_keeps_xm_market_data_origin_and_declares_simulated_execution(tmp_path: Path) -> None:
    descriptor, recorder, run = xm_lab(tmp_path)
    report = run(xm_request(descriptor, xm_parameters()))
    assert report.result.data_origins == (XM,)  # provenance des données de marché, jamais SIMULATED
    assert report.result.metrics["execution_kind"] == EXECUTION_KIND
    assert report.result.metrics["execution_costs"] == "MEASURED"
    assert report.result.metrics["execution_prudence"] == "NOT_APPLICABLE"
    assert report.result.metrics["declared_values"] == []
    assert report.exposure.data_origins == (XM,)
    assert report.result.n_observations > 0

    report = run(xm_request(descriptor, declared_slippage(), absences={"XAUUSD": no_measurement()}))
    assert report.result.data_origins == (XM,)
    assert report.result.metrics["execution_costs"] == "PARTIALLY_DECLARED"
    assert report.result.metrics["declared_values"] == ["XAUUSD.slippage_points=5 (hypothèse prudente v1)"]
    assert "PARTIALLY_DECLARED" in report.result.analysis
    basis = report.result.metrics["execution_basis"]
    assert isinstance(basis, dict)
    assert basis["xm_observed_fills"] == 0  # aucune exécution simulée n'est une exécution observée chez XM
    assert basis["per_symbol"] == {
        "XAUUSD": {
            "slippage_points": "DECLARED_ASSUMPTION",
            "liquidity_lots_per_fill": "UNBOUNDED_ASSUMPTION",
            "spread_floor_points": "XM_MEASURED_COSTS",
            "contract": "XM_SYMBOL_SPEC",
        }
    }
    assert all(str(basis[k]).startswith("ENGINE_ASSUMPTION") for k in ("fill_prices", "gap_fills", "partial_fills"))

    calls = list(recorder.calls)
    with pytest.raises(InstrumentParametersError, match="jamais déclarés"):
        run(xm_request(descriptor, fx_parameters(SOURCE, symbol="XAUUSD")))
    commission = xm_parameters().model_copy(update={"commission_per_lot_per_side": declared(0, "supposée")})
    with pytest.raises(InstrumentParametersError, match="commission_per_lot_per_side"):
        run(xm_request(descriptor, commission))
    with pytest.raises(InstrumentParametersError, match="slippage_points : 1 < mesure XM 3"):
        run(xm_request(descriptor, declared_slippage(1), {"XAUUSD": measured()}))
    for name, value in (("account_ref", "xm-demo-b"), ("symbol", "EURUSD")):
        with pytest.raises(BacktestError, match=value):
            run(xm_request(descriptor, declared_slippage(), {"XAUUSD": measured(**{name: value})}))
    assert recorder.calls == calls  # refusées avant toute exposition ni lecture


def test_silence_is_never_taken_as_the_absence_of_a_measurement(tmp_path: Path) -> None:
    descriptor, recorder, run = xm_lab(tmp_path)
    with pytest.raises(BacktestError, match="le silence ne vaut pas absence de mesure"):
        run(xm_request(descriptor, declared_slippage()))
    with pytest.raises(BacktestError, match="contradictoires"):
        run(xm_request(descriptor, declared_slippage(), {"XAUUSD": measured()}, {"XAUUSD": no_measurement()}))
    with pytest.raises(BacktestError, match="donnée pour XAUUSD"):
        run(xm_request(descriptor, declared_slippage(), absences={"XAUUSD": no_measurement("EURUSD")}))
    with pytest.raises(BacktestError, match="après l'instant de l'exécution"):
        run(xm_request(descriptor, declared_slippage(), absences={"XAUUSD": no_measurement(consulted_at_hours=1)}))
    assert recorder.calls == []  # refusées avant toute exposition ni lecture


def test_an_unverified_result_stays_exploratory_until_recomputed_with_a_measurement(tmp_path: Path) -> None:
    descriptor, recorder, run = xm_lab(tmp_path)
    absent = {"XAUUSD": no_measurement()}
    unverified = run(xm_request(descriptor, declared_slippage(), absences=absent, claim="MARKET")).result
    assert unverified.claim == "MARKET"
    assert unverified.metrics["execution_prudence"] == "UNVERIFIED"
    assert "aucune conclusion MARKET" in unverified.analysis
    assert unverified.metrics["xm_measurement_absences"] == {
        "XAUUSD": f"{no_measurement().consulted_source} (consultée le {no_measurement().consulted_at.isoformat()})"
    }
    assert conclusion_refusals(unverified) == []  # INCONCLUSIVE : recevable
    concluded = unverified.model_copy(update={"decision": "SUPPORTED"})
    assert conclusion_refusals(concluded)
    with pytest.raises(LabRegistryError, match="aucune conclusion MARKET"):
        PgLabRegistry(cast(Engine, None)).record_result(concluded, None)  # refusé avant toute écriture
    with pytest.raises(LabRegistryError, match="aucune conclusion MARKET"):
        recorder.record_result(concluded, None)
    assert conclusion_refusals(concluded.model_copy(update={"claim": "TECHNICAL"})) == []
    assert conclusion_refusals(unverified.model_copy(update={"decision": "NOT_SUPPORTED"}))

    day = fictitious_day()  # un jour non mesuré suffirait à interdire toute conclusion
    request = xm_request(descriptor, declared_slippage(), {"XAUUSD": measured()}, claim="MARKET", day=day)
    verified = run(request).result
    assert verified.metrics["execution_prudence"] == "VERIFIED"
    assert verified.metrics["xm_measurement_references"] == {"XAUUSD": ["mesure fictive de test"]}
    assert conclusion_refusals(verified.model_copy(update={"decision": "SUPPORTED"})) == []


# --- jour du serveur (H-CLK-03 : non mesuré) --------------------------------------------------------------------------

DAILY = BreakoutParameters(timeframe="H1", lookback=12, trend_timeframe="D1", trend_lookback=3, target_ranges=D(2))


def fictitious_day(minute: int = 1320, basis: str = "XM_MEASURED", **changes: object) -> ServerDay:
    """Jour fictif : il éprouve les règles, il n'est pas une mesure de XM."""
    values: dict[str, object] = {
        "server_day_id": "fictitious-day",
        "version": "1.0.0",
        "price_source": SOURCE,
        "starts": (DayStart(since=MONDAY - timedelta(days=30), utc_minute=minute),),
        "basis": basis,
        "reference": "valeur fictive de test",
    }
    return ServerDay.model_validate({**values, **changes})


def daily_request(descriptor: DatasetDescriptor, day: ServerDay | None, claim: Claim = "MARKET") -> BacktestRequest:
    parameters = xm_parameters()
    chosen = UTC_MIDNIGHT if day is None else day
    return BacktestRequest(
        spec=backtest_spec(
            descriptor,
            [parameters],
            strategy_id=BreakoutWitness.name,
            data_origins=(XM,),
            claim=claim,
            cost_assumptions=cost_assumptions_text([parameters], chosen),
        ),
        strategy_factory=lambda seed: BreakoutWitness(seed, DAILY),
        strategy_config=DAILY.as_config(),
        instruments={"XAUUSD": parameters},
        execution_timeframe="H1",
        sizing=SizingPolicy(initial_capital=D(1000)),
        server_day=chosen,
    )


HOURLY = dataclasses.replace(DAILY, trend_timeframe="H1")


def with_strategy(request: BacktestRequest, strategy: BreakoutParameters) -> BacktestRequest:
    return dataclasses.replace(
        request,
        strategy_factory=lambda seed: BreakoutWitness(seed, strategy),
        strategy_config=strategy.as_config(),
    )


@pytest.mark.parametrize("strategy", [DAILY, HOURLY])
@pytest.mark.parametrize("day", [None, fictitious_day(basis="DECLARED_ASSUMPTION")])
def test_xm_history_on_an_unmeasured_server_day_never_concludes_on_markets(
    tmp_path: Path, day: ServerDay | None, strategy: BreakoutParameters
) -> None:
    """Quelles que soient les barres lues : sans ``D1``, l'heure des swaps reste inconnue."""
    descriptor, _, run = xm_lab(tmp_path)
    result = run(with_strategy(daily_request(descriptor, day), strategy)).result
    assert result.metrics["server_day_measured"] is False
    assert "jour du serveur" in result.analysis
    for decision in ("SUPPORTED", "NOT_SUPPORTED"):
        concluding = result.model_copy(update={"decision": decision})
        assert any("jour du serveur" in reason for reason in conclusion_refusals(concluding))
        assert not has_evidence_prudence(concluding)
        for value in (None, "false", 0, 1):  # seule la valeur « vrai » vaut une mesure
            metrics = {**concluding.metrics, "server_day_measured": value}
            assert conclusion_refusals(concluding.model_copy(update={"metrics": metrics}))
    assert conclusion_refusals(result) == []  # exploratoire : il s'enregistre


def test_an_unmeasured_day_is_marked_without_looking_at_the_outcome(tmp_path: Path) -> None:
    """La règle ne dépend ni des trades ni de l'unité d'exécution, et une exécution interrompue porte la même marque."""
    descriptor, recorder, run = xm_lab(tmp_path)

    class Idle(BreakoutWitness):
        def on_bar(self, view: MarketView, book: BookView) -> Sequence[Action]:
            return []

    class Broken(BreakoutWitness):
        def on_bar(self, view: MarketView, book: BookView) -> Sequence[Action]:
            raise RuntimeError("panne fictive")

    request = daily_request(descriptor, None)
    idle = run(dataclasses.replace(request, strategy_factory=lambda seed: Idle(seed, HOURLY)))
    assert idle.outcomes["REALISTIC"].trades == ()
    assert idle.result.metrics["server_day_measured"] is False
    with pytest.raises(RuntimeError, match="panne fictive"):
        run(dataclasses.replace(request, strategy_factory=lambda seed: Broken(seed, HOURLY)))
    aborted, _ = recorder.results[-1]
    assert (aborted.status, aborted.metrics["server_day_measured"]) == ("ABORTED", False)
    assert not server_day_measured(dataclasses.replace(request, execution_timeframe="D1"))


def test_no_other_history_is_marked(tmp_path: Path) -> None:
    descriptor, _, run = xm_lab(tmp_path, DataOrigin.EXTERNAL_HISTORICAL, "ext-test")
    parameters = fx_parameters("ext-test", symbol="XAUUSD")
    request = BacktestRequest(
        spec=backtest_spec(
            descriptor,
            [parameters],
            strategy_id=BreakoutWitness.name,
            data_origins=(DataOrigin.EXTERNAL_HISTORICAL,),
        ),
        strategy_factory=lambda seed: BreakoutWitness(seed, DAILY),
        strategy_config=DAILY.as_config(),
        instruments={"XAUUSD": parameters},
        execution_timeframe="H1",
        sizing=SizingPolicy(initial_capital=D(1000)),
    )
    for strategy in (DAILY, HOURLY):
        result = run(with_strategy(request, strategy)).result
        assert result.metrics["server_day_measured"] is True and "jour du serveur" not in result.analysis


@pytest.mark.parametrize("strategy", [DAILY, HOURLY])
def test_a_measured_day_is_written_as_measured(tmp_path: Path, strategy: BreakoutParameters) -> None:
    descriptor, _, run = xm_lab(tmp_path)
    result = run(with_strategy(daily_request(descriptor, fictitious_day()), strategy)).result
    assert result.metrics["server_day_measured"] is True
    assert has_evidence_prudence(result)
    assert conclusion_refusals(result.model_copy(update={"decision": "NOT_SUPPORTED"})) == []


def test_xm_history_at_the_default_day_is_written_as_unmeasured(tmp_path: Path) -> None:
    """Exécution en H1, sans barres ``D1`` : naguère marqué mesuré, ce cas ne l'est plus, car l'heure des swaps dépend
    aussi du jour du serveur."""
    descriptor, _, run = xm_lab(tmp_path)
    result = run(xm_request(descriptor, xm_parameters())).result
    assert result.metrics["server_day_measured"] is False
    assert not has_evidence_prudence(result)
    assert conclusion_refusals(result.model_copy(update={"decision": "NOT_SUPPORTED", "claim": "MARKET"}))


def test_a_measured_day_refuses_a_swap_at_another_hour(tmp_path: Path) -> None:
    """Les swaps passent à 1320 (22 h UTC) dans ces paramètres. Leur heure est fixe : une fenêtre qui contient un
    changement d'heure du serveur est donc refusée aussi."""
    descriptor, recorder, run = xm_lab(tmp_path)
    changing = (
        DayStart(since=MONDAY - timedelta(days=30), utc_minute=1320),
        DayStart(since=MONDAY + timedelta(days=6, hours=1), utc_minute=1260),
    )
    for day in (fictitious_day(1260), fictitious_day(starts=changing)):
        with pytest.raises(BacktestError, match="swap à 1320, journée à 1260"):
            run(daily_request(descriptor, day))
    assert recorder.runs == []
    later = (changing[0], DayStart(since=descriptor.period_end + timedelta(days=7, hours=1), utc_minute=1260))
    earlier = (
        DayStart(since=MONDAY - timedelta(days=30), utc_minute=1260),
        DayStart(since=MONDAY - timedelta(hours=23), utc_minute=1320),
    )
    for starts in (later, earlier):  # changement hors de la fenêtre lue, après puis avant elle
        run(daily_request(descriptor, fictitious_day(starts=starts)))
    declared_day = fictitious_day(1260, "DECLARED_ASSUMPTION")
    written = run(daily_request(descriptor, declared_day)).result.metrics["server_day"]
    assert isinstance(written, dict)
    assert written["rollover_disagreements"] == ["XAUUSD : swap à 1320, journée à 1260 (minutes UTC)"]


@pytest.mark.parametrize(("strategy", "baseline"), [(DAILY, None), (HOURLY, None), (HOURLY, HOURLY), (HOURLY, DAILY)])
@pytest.mark.parametrize("day", [None, fictitious_day(basis="DECLARED_ASSUMPTION"), fictitious_day()])
def test_a_walk_forward_carries_the_unmeasured_day_to_its_market_evidence(
    tmp_path: Path, day: ServerDay | None, strategy: BreakoutParameters, baseline: BreakoutParameters | None
) -> None:
    """Le témoin compte aussi : la stratégie est jugée contre lui. Quelles que soient les barres lues par l'une ou
    l'autre, seul un jour mesuré vaut une mesure."""
    registered = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    descriptor, recorder, _ = xm_lab(tmp_path)
    request = with_strategy(daily_request(descriptor, day), strategy)
    spec = request.spec.model_copy(update={"registered_at": registered, "spec_sha256": None})
    request = dataclasses.replace(request, spec=spec.model_copy(update={"spec_sha256": spec_digest(spec)}))
    report = run_walk_forward_experiment(
        WalkForwardRequest(
            backtest=request,
            scheme=WalkForwardScheme(
                mode="ANCHORED", train_trading_days=8, test_trading_days=5, embargo_trading_days=1
            ),
            baseline_factory=None if baseline is None else lambda seed: BreakoutWitness(seed, baseline),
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
    unmeasured = day is None or day.basis != "XM_MEASURED"
    assert report.result.metrics["server_day_measured"] is (not unmeasured)
    evidence = market_evidence(report, configurations_tested=1, pbo=None, deflated_sharpe=None)
    assert evidence.server_day_measured is not unmeasured
    assert has_evidence_prudence(report.result) is not unmeasured


def test_an_early_swap_minute_is_refused_on_xm_history_too(tmp_path: Path) -> None:
    """Règle datée de ``test_lab_rollover_rule.py`` : une minute mesurée n'y échappe pas."""
    descriptor, recorder, run = xm_lab(tmp_path)
    early = Sourced(value=D(0), basis="XM_MEASURED_COSTS", reference="mesure fictive de test")
    request = xm_request(descriptor, xm_parameters(costs=measured(rollover_utc_minute=early)))
    for registered, refused in ((ROLLOVER_RULE_ADOPTED_AT, True), (CLOCK_START, False)):
        spec = request.spec.model_copy(update={"registered_at": registered, "spec_sha256": None})
        dated = dataclasses.replace(request, spec=spec.model_copy(update={"spec_sha256": spec_digest(spec)}))
        if not refused:
            assert run(dated).result.status == "COMPLETED"
            continue
        with pytest.raises(InstrumentParametersError, match="14 h UTC"):
            run(dated)
        assert recorder.calls == []


# --- défauts de données ouverts ---------------------------------------------------------------------------------------


def without_friday(moment: datetime) -> bool:
    """Panne collée au week-end : le vendredi de la quatrième semaine manque, du jeudi 21 h au vendredi 21 h UTC."""
    start = MONDAY + timedelta(days=24, hours=-3)
    return not start <= moment < start + timedelta(days=1)


def other_request(descriptor: DatasetDescriptor, origin: DataOrigin, claim: Claim = "MARKET") -> BacktestRequest:
    """Demande sur un historique qui ne vient pas d'XM."""
    parameters = fx_parameters(descriptor.price_source, symbol="XAUUSD")
    return BacktestRequest(
        spec=backtest_spec(
            descriptor,
            [parameters],
            strategy_id=BreakoutWitness.name,
            data_origins=(origin,),
            claim=claim,
        ),
        strategy_factory=lambda seed: BreakoutWitness(seed, HOURLY),
        strategy_config=HOURLY.as_config(),
        instruments={"XAUUSD": parameters},
        execution_timeframe="H1",
        sizing=SizingPolicy(initial_capital=D(1000)),
    )


def test_an_outage_beside_a_weekend_never_concludes_on_markets(tmp_path: Path) -> None:
    descriptor, recorder, run = xm_lab(tmp_path, keep=without_friday)
    request = with_strategy(daily_request(descriptor, fictitious_day()), HOURLY)  # jour mesuré : seul le défaut compte
    result = run(request).result
    assert result.metrics["data_quality_resolved"] is False
    defects = result.metrics["data_defects"]
    assert isinstance(defects, dict)
    (found,) = defects.values()
    assert isinstance(found, dict) and found["checks"] == {"GAP": 1}
    report = recorder.catalog.quality_reports(descriptor)[-1]
    assert found["report_id"] == str(report.report_id)
    assert "défaut de données" in result.analysis
    assert conclusion_refusals(result) == []  # exploratoire : il s'enregistre
    for decision in ("SUPPORTED", "NOT_SUPPORTED"):
        concluding = result.model_copy(update={"decision": decision})
        (reason,) = conclusion_refusals(concluding)
        assert "défaut de données" in reason and not has_evidence_prudence(concluding)
        with pytest.raises(LabRegistryError, match="défaut de données"):
            recorder.record_result(concluding, None)
        for value in (None, "true", 0, 1):  # seule la valeur « vrai » vaut une résolution
            metrics = {**concluding.metrics, "data_quality_resolved": value}
            assert conclusion_refusals(concluding.model_copy(update={"metrics": metrics}))
        absent = {key: value for key, value in concluding.metrics.items() if key != "data_quality_resolved"}
        assert conclusion_refusals(concluding.model_copy(update={"metrics": absent}))  # une clé absente non plus


@pytest.mark.parametrize("broken", [True, False])
def test_an_interrupted_run_carries_the_defect_too(tmp_path: Path, broken: bool) -> None:
    """Jamais vraie : fausse sur un défaut ouvert, sinon absente (rien n'a été vérifié jusqu'au bout)."""
    descriptor, recorder, run = xm_lab(tmp_path, keep=without_friday if broken else lambda _: True)

    class Broken(BreakoutWitness):
        def on_bar(self, view: MarketView, book: BookView) -> Sequence[Action]:
            raise RuntimeError("panne fictive")

    with pytest.raises(RuntimeError, match="panne fictive"):
        run(dataclasses.replace(daily_request(descriptor, None), strategy_factory=lambda seed: Broken(seed, HOURLY)))
    aborted, _ = recorder.results[-1]
    assert (aborted.status, aborted.metrics.get("data_quality_resolved")) == ("ABORTED", False if broken else None)


@pytest.mark.parametrize("broken", [True, False])
def test_an_external_history_follows_the_same_rule(tmp_path: Path, broken: bool) -> None:
    keep = without_friday if broken else lambda _: True
    descriptor, _, run = xm_lab(tmp_path, DataOrigin.EXTERNAL_HISTORICAL, "ext-test", keep)
    result = run(other_request(descriptor, DataOrigin.EXTERNAL_HISTORICAL)).result
    assert result.metrics["data_quality_resolved"] is not broken  # toujours écrite sur un résultat complet
    assert ("data_defects" in result.metrics) is broken
    assert ("défaut de données" in result.analysis) is broken


def test_a_simulated_dataset_is_never_marked(tmp_path: Path) -> None:
    """Il ne conclut jamais sur un marché : son défaut ne compte pas ; la clé reste vraie, aucun constat écrit."""
    descriptor, recorder, run = xm_lab(tmp_path, DataOrigin.SIMULATED, "sim-test", without_friday)
    assert open_defects(recorder.catalog.quality_reports(descriptor)[-1])  # le défaut existe bien
    result = run(other_request(descriptor, DataOrigin.SIMULATED, "SYNTHETIC")).result
    assert result.metrics["data_quality_resolved"] is True and "data_defects" not in result.metrics
    assert "défaut de données" not in result.analysis


@pytest.mark.parametrize("broken", [True, False])
def test_a_walk_forward_carries_the_defect_to_its_market_evidence(tmp_path: Path, broken: bool) -> None:
    keep = without_friday if broken else lambda _: True
    registered = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    descriptor, recorder, _ = xm_lab(tmp_path, keep=keep)
    request = with_strategy(daily_request(descriptor, fictitious_day()), HOURLY)
    spec = request.spec.model_copy(update={"registered_at": registered, "spec_sha256": None})
    request = dataclasses.replace(request, spec=spec.model_copy(update={"spec_sha256": spec_digest(spec)}))
    report = run_walk_forward_experiment(
        WalkForwardRequest(
            backtest=request,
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
    assert report.result.metrics["data_quality_resolved"] is not broken
    evidence = market_evidence(report, configurations_tested=1, pbo=None, deflated_sharpe=None)
    assert evidence.data_quality_resolved is not broken
    assert has_evidence_prudence(report.result) is not broken


@pytest.mark.parametrize("case", ["declared", "prior-undeclared", "own-undeclared"])
def test_a_declared_use_from_another_broker_counts_on_xm_history(tmp_path: Path, case: str) -> None:
    """L'usage déclaré du cadrage porte sur un autre courtier : la même période chez XM n'est pas vierge pour autant.
    Une équivalence absente, de l'usage antérieur ou du jeu lu, fait refuser l'exécution avant toute lecture, jamais
    lire « rien en commun »."""
    registered = datetime(2026, 12, 8, 12, 0, tzinfo=UTC)
    descriptor, recorder, _ = xm_lab(tmp_path)
    request = with_strategy(daily_request(descriptor, None), HOURLY)
    spec = request.spec.model_copy(update={"registered_at": registered, "spec_sha256": None})
    request = dataclasses.replace(request, spec=spec.model_copy(update={"spec_sha256": spec_digest(spec)}))
    split = request.spec.split
    assert split is not None
    gold = recorder.index.equivalences[0]
    other = InstrumentRef(price_source="other-broker", symbol="OTHER.x")
    twin = gold.model_copy(update={"price_source": other.price_source, "symbol": other.symbol})
    both = EquivalenceIndex([gold, twin])
    prior = DataExposure(
        exposure_id=uuid7(),
        exposed_at=registered,
        role="DECLARED",
        instruments=(other,),
        start=split.start,
        end=split.end,
        data_origins=(DataOrigin.EXTERNAL_HISTORICAL,),
        evidence="usage antérieur déclaré",
    )
    if case == "own-undeclared":  # le registre lui-même ne connaît pas le sous-jacent du jeu XM
        recorder.index = EquivalenceIndex([])
    equivalences = both if case == "declared" else recorder.index

    def run() -> WalkForwardReport:
        return run_walk_forward_experiment(
            WalkForwardRequest(
                backtest=request,
                scheme=WalkForwardScheme(
                    mode="ANCHORED", train_trading_days=8, test_trading_days=5, embargo_trading_days=1
                ),
            ),
            recorder=recorder,
            catalog=recorder.catalog,
            clock=FixedClock(registered + timedelta(hours=1)),
            repository=repository_root(),
            bound=load_validation_config().for_registration(registered),
            prior_exposures=[] if case == "own-undeclared" else [prior],
            family_experiment_ids=[],
            equivalences=equivalences,
        )

    if case == "declared":
        report = run()
        assert report.walk_forward.previously_exposed_windows == len(report.windows) > 0
        return
    if case == "prior-undeclared":
        with pytest.raises(ValidationRuleError, match=r"sous-jacent non déclaré.*other-broker:OTHER\.x"):
            run()
    else:
        with pytest.raises(LabRegistryError, match=r"équivalence non déclarée.*XAUUSD"):
            run()
    assert recorder.results[-1][0].status == "ABORTED" and not recorder.exposures  # rien n'a été consigné ni lu
