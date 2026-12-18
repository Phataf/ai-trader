"""Outils communs des tests du moteur de backtest (jalon 2.3). Données fictives, provenance SIMULATED seulement."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from traderia.core.contracts import (
    Approach,
    Bar,
    DataOrigin,
    ExperimentResult,
    ManagementAction,
    ManagementIntent,
    OrderType,
    Side,
    StrategyHorizon,
    StrategyRef,
    TradeIntent,
    TradingMode,
    ValidationStatus,
)
from traderia.core.contracts.lab import (
    ChronologicalSplit,
    CostStress,
    DatasetDescriptor,
    DatasetRef,
    ExperimentSpec,
    PrimaryTest,
)
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import FixedClock
from traderia.lab.backtest import (
    BACKTEST_ACCOUNT,
    BarSeries,
    BookView,
    InstrumentParameters,
    MarketView,
    cost_assumptions_text,
    declared,
)
from traderia.lab.backtest.strategy import Action
from traderia.lab.data import DatasetCatalog, generate_simulated
from traderia.lab.data.simulated import SimulationParameters, VolatilityRegime
from traderia.lab.registry import (
    DataExposure,
    EquivalenceIndex,
    InstrumentEquivalence,
    InstrumentRef,
    LabRegistryError,
    ResearchRun,
    check_exposure,
    check_session_exposures,
    conclusion_refusals,
    spec_digest,
)

MONDAY = datetime(2026, 1, 5, tzinfo=UTC)
"""Lundi 5 janvier 2026, 0 h UTC."""
H1 = timedelta(hours=1)
REF = StrategyRef(
    approach=Approach.DETERMINISTIC,
    strategy_id="scripted-test",
    strategy_version="1.0.0",
    artifact_sha256="a" * 64,
    config_sha256="b" * 64,
    declared_status=ValidationStatus.DRAFT,
    horizon=StrategyHorizon.INTRADAY,
)
D = Decimal


def bar(
    moment: datetime,
    o: str,
    h: str,
    low: str,
    c: str,
    *,
    spread: int = 0,
    symbol: str = "TEST",
    timeframe: Timeframe = "H1",
) -> Bar:
    return Bar(
        account_ref="sim-lab",
        symbol=symbol,
        timeframe=timeframe,
        open_time_utc=moment,
        open=D(o),
        high=D(h),
        low=D(low),
        close=D(c),
        tick_volume=10,
        spread_points=spread,
        data_origin=DataOrigin.SIMULATED,
    )


def flat_bars(count: int, price: str = "100.00", *, start: datetime = MONDAY, spread: int = 0) -> list[Bar]:
    """Barres horaires plates à ``price`` (± 0,10), sans tendance."""
    p = D(price)
    return [
        bar(start + H1 * i, str(p), str(p + D("0.10")), str(p - D("0.10")), str(p), spread=spread) for i in range(count)
    ]


def parameters(symbol: str = "TEST", **changes: Any) -> InstrumentParameters:
    """Instrument fictif simple : 1 unité de prix = 1 unité de monnaie par lot ; tout est hypothèse déclarée."""
    why = "instrument fictif des tests du moteur"
    values: dict[str, Any] = {
        "parameters_id": "test-instrument",
        "version": "1.0.0",
        "symbol": symbol,
        "price_source": "sim-test",
        "account_currency": "USD",
        "digits": 2,
        "point": declared("0.01", why),
        "tick_size": declared("0.01", why),
        "tick_value": declared("0.01", why),
        "contract_size": declared("1", why),
        "volume_min": declared("0.01", why),
        "volume_max": declared("1000", why),
        "volume_step": declared("0.01", why),
        "stops_level_points": declared("0", why),
        "margin_rate": declared("0.01", why),
        "spread_floor_points": declared("0", why),
        "commission_per_lot_per_side": declared("0", why),
        "slippage_points": declared("0", why),
        "swap_long_points": declared("0", why),
        "swap_short_points": declared("0", why),
        "rollover_utc_minute": declared("1320", why),
        "swap_triple_weekday": declared("3", why),
    }
    for name, value in changes.items():
        values[name] = (
            declared(value, why)
            if isinstance(value, str | int | Decimal)
            and name
            not in (
                "parameters_id",
                "version",
                "symbol",
                "price_source",
                "account_currency",
                "digits",
            )
            else value
        )
    return InstrumentParameters.model_validate(values)


def entry(
    now: datetime,
    side: Side,
    stop: str,
    *,
    target: str | None = None,
    order_type: OrderType = OrderType.MARKET,
    price: str | None = None,
    expires: timedelta = H1,
    pending: timedelta = 3 * H1,
    risk: str | None = None,
    symbol: str = "TEST",
    **changes: Any,
) -> TradeIntent:
    values: dict[str, Any] = {
        "intent_id": uuid4(),
        "created_at": now,
        "expires_at": now + expires,
        "account_ref": BACKTEST_ACCOUNT,
        "mode": TradingMode.DEMO,
        "symbol": symbol,
        "side": side,
        "order_type": order_type,
        "entry_price": None if price is None else D(price),
        "stop_loss": D(stop),
        "take_profit": None if target is None else D(target),
        "pending_expires_at": None if order_type is OrderType.MARKET else now + expires + pending,
        "requested_risk_fraction": None if risk is None else D(risk),
        "source": REF,
        "rationale": "test",
        "data_origin": DataOrigin.SIMULATED,
    }
    return TradeIntent.model_validate({**values, **changes})


def manage(
    now: datetime,
    action: ManagementAction,
    *,
    ticket: int,
    stop: str | None = None,
    volume: str | None = None,
    symbol: str = "TEST",
) -> ManagementIntent:
    on_order = action is ManagementAction.CANCEL_PENDING
    return ManagementIntent(
        intent_id=uuid4(),
        created_at=now,
        expires_at=now + H1,
        account_ref=BACKTEST_ACCOUNT,
        mode=TradingMode.DEMO,
        action=action,
        position_ticket=None if on_order else ticket,
        order_ticket=ticket if on_order else None,
        symbol=symbol,
        new_stop_loss=None if stop is None else D(stop),
        close_volume_lots=None if volume is None else D(volume),
        source=REF,
        rationale="test",
    )


Script = Callable[[MarketView, BookView], Sequence[Action]]


@dataclass
class Scripted:
    """Stratégie scriptée : à l'instant ``t`` (clôture), rend ``script[t](view, book)``."""

    script: Mapping[datetime, Script]
    extra: tuple[Timeframe, ...] = ()
    seen: list[tuple[datetime, BookView]] = field(default_factory=list)

    @property
    def ref(self) -> StrategyRef:
        return REF

    @property
    def timeframes(self) -> tuple[Timeframe, ...]:
        return self.extra

    def on_bar(self, view: MarketView, book: BookView) -> Sequence[Action]:
        self.seen.append((view.now, book))
        action = self.script.get(view.now)
        return action(view, book) if action else ()


def at(hours: int, start: datetime = MONDAY) -> datetime:
    """Clôture de la barre horaire numéro ``hours - 1`` (instant de décision)."""
    return start + H1 * hours


def series_of(bars: Iterable[Bar]) -> dict[tuple[str, Timeframe], BarSeries]:
    items = list(bars)
    return {(items[0].symbol, items[0].timeframe): BarSeries(items)}


# --- jeux simulés du catalogue et spécifications ----------------------------------------------------------------------

SIM_SYMBOL = "SIMFX"
CLOCK_START = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)


def simulated_dataset(
    catalog: DatasetCatalog, *, seed: int = 7, bars: int = 3000, timeframe: Timeframe = "M15", version: str = "1.0.0"
) -> DatasetDescriptor:
    params = SimulationParameters(
        symbol=SIM_SYMBOL,
        timeframe=timeframe,
        start=MONDAY,
        bars=bars,
        initial_price=D("1.10000"),
        digits=5,
        spread_points=12,
        regimes=(
            VolatilityRegime(label="calm", annual_volatility=0.06, mean_duration_bars=400),
            VolatilityRegime(label="trend", annual_volatility=0.12, annual_drift=0.8, mean_duration_bars=300),
        ),
    )
    descriptor, _ = generate_simulated(
        catalog,
        params,
        seed=seed,
        dataset_id="sim-backtest-fx",
        version=version,
        title="FX simulé pour les tests du moteur",
        clock=FixedClock(CLOCK_START),
    )
    return descriptor


def fx_parameters(price_source: str, **changes: Any) -> InstrumentParameters:
    why = "hypothèse déclarée pour test technique sur données simulées (aucune mesure XM)"
    values: dict[str, Any] = {
        "parameters_id": "simfx-technical",
        "version": "1.0.0",
        "symbol": SIM_SYMBOL,
        "price_source": price_source,
        "account_currency": "USD",
        "digits": 5,
        "point": declared("0.00001", why),
        "tick_size": declared("0.00001", why),
        "tick_value": declared("1", why),
        "contract_size": declared("100000", why),
        "volume_min": declared("0.01", why),
        "volume_max": declared("50", why),
        "volume_step": declared("0.01", why),
        "stops_level_points": declared("0", why),
        "margin_rate": declared("0.01", why),
        "spread_floor_points": declared("10", why),
        "commission_per_lot_per_side": declared("3.5", why),
        "slippage_points": declared("2", why),
        "swap_long_points": declared("-5", why),
        "swap_short_points": declared("-2", why),
        "rollover_utc_minute": declared("1320", why),
        "swap_triple_weekday": declared("3", why),
    }
    values.update(changes)
    return InstrumentParameters.model_validate(values)


def dataset_ref(descriptor: DatasetDescriptor) -> DatasetRef:
    return DatasetRef(
        dataset_id=descriptor.dataset_id,
        version=descriptor.version,
        content_sha256=descriptor.content_sha256,
        data_origin=descriptor.data_origin,
        price_source=descriptor.price_source,
        symbols=descriptor.symbols,
    )


def backtest_spec(
    descriptor: DatasetDescriptor,
    instruments: Iterable[InstrumentParameters],
    *,
    strategy_id: str,
    strategy_version: str = "1.0.0",
    purpose: str = "EXPLORATORY",
    seed: int = 11,
    register: bool = True,
    **changes: Any,
) -> ExperimentSpec:
    start = descriptor.period_start
    end = descriptor.period_end
    span = end - start
    split = ChronologicalSplit(
        holdout_id="sim-holdout",
        holdout_symbols=descriptor.symbols,
        start=start,
        train_end=start + span * 0.5,
        validation_end=start + span * 0.7,
        end=end,
    )
    correction = "BENJAMINI_HOCHBERG" if purpose == "EXPLORATORY" else "HOLM"
    values: dict[str, Any] = {
        "experiment_id": uuid4(),
        "registered_at": CLOCK_START,
        "registered_by": "LAB_AGENT",
        "title": "test technique du moteur",
        "kind": "STRATEGY_BACKTEST",
        "hypothesis": "le moteur exécute la stratégie témoin de bout en bout",
        "hypothesis_origin": "DATA",
        "family": "engine-tests",
        "purpose": purpose,
        "claim": "TECHNICAL",
        "primary_test": PrimaryTest(
            metric="mean_r", statistic="mean-r-t-test", alternative="GREATER", alpha=0.05, correction=correction
        ),
        "metrics": ("mean_r", "total_r"),
        "strategy_id": strategy_id,
        "strategy_version": strategy_version,
        "data_origins": (DataOrigin.SIMULATED,),
        "datasets": (dataset_ref(descriptor),),
        "split": split,
        "sample_description": "barres simulées",
        "min_sample": 10,
        "min_sample_unit": "TRADES",
        "success_criteria": "exécution complète",
        "failure_criteria": "erreur",
        "futility_rule": "aucune",
        "cost_assumptions": cost_assumptions_text(instruments),
        "cost_stress": CostStress(),
        "seed": seed,
    }
    spec = ExperimentSpec.model_validate({**values, **changes})
    return spec.model_copy(update={"spec_sha256": spec_digest(spec)}) if register else spec


class MemoryRecorder:
    """Registre en mémoire : mêmes règles d'exposition que ``PgLabRegistry`` (module ``exposure``), ordre des appels
    conservé pour vérifier que l'exposition précède la lecture."""

    def __init__(self, catalog: DatasetCatalog, equivalences: Iterable[InstrumentEquivalence] = ()) -> None:
        self.catalog = catalog
        self.index = EquivalenceIndex(equivalences)
        self.calls: list[str] = []
        self.runs: list[ResearchRun] = []
        self.exposures: list[DataExposure] = []
        self.results: list[tuple[ExperimentResult, UUID | None]] = []
        self.refuse_exposure = False

    def closure(self, keys: Iterable[str]) -> tuple[tuple[str, ...], tuple[InstrumentRef, ...]]:
        datasets = tuple(sorted(set(keys)))
        refs = set()
        for key in datasets:
            dataset_id, version = key.split("@")
            descriptor = self.catalog.get(dataset_id, version)
            refs |= {InstrumentRef(price_source=descriptor.price_source, symbol=s) for s in descriptor.symbols}
        self.calls.append("closure")
        return datasets, tuple(sorted(refs, key=lambda r: r.key))

    def start_run(self, run: ResearchRun) -> None:
        self.calls.append("start_run")
        self.runs.append(run)

    def record_exposure(self, exposure: DataExposure) -> None:
        self.calls.append("record_exposure")
        if self.refuse_exposure:
            raise RuntimeError("exposition refusée (test)")
        check_exposure(exposure, self.exposures, self.index)
        self.exposures.append(exposure)

    def record_session_exposures(self, exposures: Sequence[DataExposure]) -> None:
        self.calls.append("record_session_exposures")
        check_session_exposures(exposures, self.exposures, self.index)  # tout ou rien
        self.exposures.extend(exposures)

    def record_result(self, result: ExperimentResult, run_id: UUID | None) -> None:
        self.calls.append("record_result")
        refusals = conclusion_refusals(result)
        if refusals:
            raise LabRegistryError(" ; ".join(refusals))
        self.results.append((result, run_id))


def repository_root() -> Path:
    return Path(__file__).resolve().parents[1]
