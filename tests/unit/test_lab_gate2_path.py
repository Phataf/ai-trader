"""Parcours de la porte 2 de bout en bout, sans base : jeu -> catalogue (``check_bars``) -> backtest de
trend-breakout (scénario réaliste et spreads multipliés par 1,5) -> trois sous-périodes -> évaluation -> rapport.

(a) Chemin principal : un jeu ``SIMULATED`` du catalogue. Le rapport le dit en tête, et G5 n'est pas tenu.
(b) Variante d'import : des barres **fictives**, écrites en CSV par le test et passées par ``import_mt5_csv`` sous
``ext-fixture-fictive``. L'importeur range tout CSV en ``EXTERNAL_HISTORICAL`` : cette variante prouve le circuit
d'import seulement, et aucune assertion ni aucun texte n'y porte sur G5.

Aucune admission : l'entrée en démo reste une décision du propriétaire. Ces tests prouvent le circuit, jamais un
avantage de marché.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.lab_backtest_support import (
    CLOCK_START,
    MONDAY,
    SIM_SYMBOL,
    MemoryRecorder,
    backtest_spec,
    fx_parameters,
    repository_root,
    simulated_dataset,
)
from tests.unit.test_lab_exposures import equivalence
from tests.unit.test_strategies_library import specification
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import DatasetDescriptor, DatasetLicence
from traderia.core.ports import FixedClock
from traderia.lab.backtest import BacktestReport, BacktestRequest, SizingPolicy, run_backtest_experiment
from traderia.lab.backtest.gate2 import Gate2Report, assess_gate2, gate2_subperiods
from traderia.lab.backtest.metrics import trade_count
from traderia.lab.backtest.runner import load_request_bars
from traderia.lab.data import CsvSource, DatasetCatalog, TimeBasis, generate_bars, import_mt5_csv
from traderia.lab.data.simulated import SimulationParameters, VolatilityRegime
from traderia.lab.library import BACKTEST_CONTEXT
from traderia.lab.validation import TradingCalendar
from traderia.strategies import TREND_BREAKOUT, build_strategy

pytestmark = pytest.mark.unit

D = Decimal
STRATEGY = specification(TREND_BREAKOUT, timeframe="M15", lookback=10, trend_lookback=3)
FICTIVE_FEED = "ext-fixture-fictive-feed"


def fictive_dataset(catalog: DatasetCatalog, root: Path) -> DatasetDescriptor:
    """Barres fictives déterministes, écrites en CSV et passées par l'importeur des historiques externes."""
    params = SimulationParameters(
        symbol=SIM_SYMBOL,
        timeframe="M15",
        start=MONDAY,
        bars=3000,
        initial_price=D("1.10000"),
        digits=5,
        spread_points=12,
        regimes=(
            VolatilityRegime(label="calm", annual_volatility=0.06, mean_duration_bars=400),
            VolatilityRegime(label="trend", annual_volatility=0.12, annual_drift=0.8, mean_duration_bars=300),
        ),
    )
    lines = [
        f"{b.open_time_utc:%Y-%m-%d %H:%M:%S},{b.open},{b.high},{b.low},{b.close},{b.tick_volume},{b.spread_points}"
        for b in generate_bars(params, seed=7)
    ]
    raw = root / "raw-fictive"
    raw.mkdir(parents=True)
    path = raw / f"{SIM_SYMBOL}_m15_fictive.csv"
    path.write_text("\n".join(["datetime,open,high,low,close,volume,spread", *lines]) + "\n", encoding="utf-8")
    licence = DatasetLicence(
        licence="données fictives de test",
        evidence="tests/unit/test_lab_gate2_path.py",
        checked_at=CLOCK_START,
        checked_by="OWNER",
        research_use=True,
        storage=True,
    )
    descriptor, _ = import_mt5_csv(
        catalog,
        [CsvSource(path, SIM_SYMBOL)],
        dataset_id="ext-fixture-fictive-m15",
        version="1.0.0",
        title="Barres M15 fictives (circuit d'import de la porte 2)",
        timeframe="M15",
        account_ref="ext-fixture-fictive",
        price_source=FICTIVE_FEED,
        time_basis=TimeBasis("UTC"),
        licence=licence,
        source_ref="fichier fictif généré par le test",
        clock=FixedClock(CLOCK_START),
    )
    return descriptor


@dataclass
class Path2:
    catalog: DatasetCatalog
    descriptor: DatasetDescriptor
    recorder: MemoryRecorder
    root: Path
    executed: BacktestRequest | None = None  # dernière demande exécutée (le moteur refuse une autre stratégie)

    @classmethod
    def simulated(cls, root: Path) -> Path2:
        catalog = DatasetCatalog(root / "catalog")
        return cls(catalog, simulated_dataset(catalog, bars=3000), MemoryRecorder(catalog), root)

    @classmethod
    def fictive(cls, root: Path) -> Path2:
        catalog = DatasetCatalog(root / "catalog")
        declared = equivalence(
            FICTIVE_FEED,
            SIM_SYMBOL,
            "fx:EUR/USD",
            evidence_fields={"currency_base": "EUR", "currency_profit": "USD"},
        )
        return cls(catalog, fictive_dataset(catalog, root), MemoryRecorder(catalog, [declared]), root)

    def request(self) -> BacktestRequest:
        instrument = fx_parameters(self.descriptor.price_source)
        changes: dict[str, Any] = {"data_origins": (self.descriptor.data_origin,)}
        spec = backtest_spec(
            self.descriptor,
            [instrument],
            strategy_id=STRATEGY.strategy_id,
            strategy_version=STRATEGY.version,
            **changes,
        )
        return BacktestRequest(
            spec=spec,
            strategy_factory=lambda seed: build_strategy(STRATEGY, BACKTEST_CONTEXT),
            strategy_config=dict(STRATEGY.parameters),
            instruments={SIM_SYMBOL: instrument},
            execution_timeframe="M15",
            sizing=SizingPolicy(initial_capital=D(1000)),
        )

    def run(self) -> tuple[BacktestReport, Gate2Report]:
        request = self.executed = self.request()
        clock = FixedClock(CLOCK_START)
        report = run_backtest_experiment(
            request,
            recorder=self.recorder,
            catalog=self.catalog,
            clock=clock,
            repository=repository_root(),
            journal_root=self.root / "journals",
        )
        start, end = report.exposure.start, report.exposure.end
        bars = load_request_bars(request, catalog=self.catalog, clock=clock, start=start, end=end)
        calendar = TradingCalendar.from_timestamps(b.open_time_utc for b in bars)
        return report, assess_gate2(report, gate2_subperiods(calendar, start, end))


def consistent(report: BacktestReport, gate: Gate2Report) -> None:
    """Chaque critère suit ses propres chiffres, relus dans le rapport de backtest."""
    met = {c.code: c.met for c in gate.criteria}
    assert list(met) == ["G1_NET_AFTER_COSTS", "G2_SPREAD_STRESS", "G3_SUBPERIODS", "G4_MIN_TRADES", "G5_DATA_SOURCE"]
    assert gate.n_trades == trade_count(report.outcomes["REALISTIC"])
    assert met["G1_NET_AFTER_COSTS"] is (gate.net_realistic > 0)
    assert met["G2_SPREAD_STRESS"] is (gate.net_spread_stress > 0)
    assert met["G3_SUBPERIODS"] is (sum(net > 0 for net in gate.subperiod_net) >= 2)
    assert met["G4_MIN_TRADES"] is (gate.n_trades >= 150)
    assert gate.spread_multiplier >= D("1.5")
    assert "décision du propriétaire" in gate.text()


def test_the_main_path_on_a_simulated_dataset_never_passes_the_source_criterion(tmp_path: Path) -> None:
    path = Path2.simulated(tmp_path / "a")
    report, gate = path.run()
    assert path.descriptor.data_origin is DataOrigin.SIMULATED
    assert report.result.data_origins == (DataOrigin.SIMULATED,)
    assert path.executed is not None and path.executed.spec.strategy_id == TREND_BREAKOUT.strategy_id
    consistent(report, gate)
    assert gate.data_origin is DataOrigin.SIMULATED
    assert {c.code: c.met for c in gate.criteria}["G5_DATA_SOURCE"] is False
    assert not gate.all_met
    banner = gate.text().splitlines()[0]
    assert "SIMULATED" in banner and "jamais une mesure XM" in banner


def test_the_simulated_path_replays_to_the_same_assessment(tmp_path: Path) -> None:
    _, first = Path2.simulated(tmp_path / "one").run()
    _, second = Path2.simulated(tmp_path / "two").run()
    assert (first.criteria, first.net_realistic, first.net_spread_stress, first.subperiod_net, first.n_trades) == (
        second.criteria,
        second.net_realistic,
        second.net_spread_stress,
        second.subperiod_net,
        second.n_trades,
    )


def test_fictive_bars_through_import_mt5_csv_prove_the_circuit_only(tmp_path: Path) -> None:
    path = Path2.fictive(tmp_path / "b")
    assert "fictive" in path.descriptor.dataset_id and "fictives" in path.descriptor.title
    report, gate = path.run()
    assert report.result.data_origins == (path.descriptor.data_origin,)  # la provenance suit le jeu, sans argument
    assert gate.data_origin is path.descriptor.data_origin
    met = {c.code: c.met for c in gate.criteria}
    assert met["G4_MIN_TRADES"] is (gate.n_trades >= 150)
    assert len(gate.subperiods) == 3
