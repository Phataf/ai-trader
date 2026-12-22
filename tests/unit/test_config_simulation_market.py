"""Marché simulé commun (``config/ops/simulation-market.yaml``) : un seul fichier dit au producteur et au courtier
factice quel jeu lire, avec quelle empreinte, quel décalage, quel instrument et quel compte."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.strategy_start_support import SESSION
from traderia.config.loading import ConfigError
from traderia.config.simulation_market import SimulationMarket, load_simulation_market
from traderia.config.strategy_sim import load_strategy_sim_config
from traderia.core.contracts import DataOrigin
from traderia.core.ports import FixedClock
from traderia.lab.data import DatasetCatalog, generate_simulated
from traderia.lab.data.simulated import SimulationParameters, VolatilityRegime
from traderia.storage.dataset_bars import DatasetBarsError
from traderia.storage.shifted_bars import ShiftedBars
from traderia.strategy_runtime.producer import open_market_bars, open_producer

pytestmark = pytest.mark.unit

OPS = Path(__file__).resolve().parents[2] / "config" / "ops"
MARKET = OPS / "simulation-market.yaml"
STRATEGY = OPS / "strategy-sim.yaml"
NOW = datetime(2026, 12, 23, 12, tzinfo=UTC)


def raw(path: Path = MARKET) -> dict[str, Any]:
    values: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return values


def written(tmp_path: Path, values: dict[str, Any], name: str = "simulation-market.yaml") -> Path:
    path = tmp_path / name
    path.write_text(yaml.safe_dump(values), encoding="utf-8", newline="\n")
    return path


def test_the_shipped_market_is_the_one_of_the_demonstration() -> None:
    market = load_simulation_market(MARKET)
    assert (market.account_ref, market.shift_weeks) == ("sim-fake", 156)
    assert market.points == {"EURUSD": Decimal("0.00001")}
    assert market.directories["M15"] == Path("data/sim/sim-mvp-eurusd-m15-direct/1.0.0")
    assert market.content["M15"] == "98998941e8d49a62f0cc1ecd33ccea4cc91414bb07325aef03039f55258b156e"
    assert set(market.content) == set(market.directories)


def test_the_strategy_file_repeats_nothing_of_the_market(tmp_path: Path) -> None:
    assert not set(raw(STRATEGY)) & {*SimulationMarket.model_fields, "market"}
    config = load_strategy_sim_config(STRATEGY)
    assert config.market == load_simulation_market(MARKET)
    assert not hasattr(config, "account_ref")  # le compte des intentions vient de la session, jamais du marché
    written(tmp_path, raw())
    for key, value in (("account_ref", "sim-other"), ("market", raw())):
        with pytest.raises(ConfigError):
            load_strategy_sim_config(written(tmp_path, {**raw(STRATEGY), key: value}, "strategy-sim.yaml"))


def test_a_strategy_file_without_its_market_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_strategy_sim_config(written(tmp_path, raw(STRATEGY), "strategy-sim.yaml"))


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("shift_weeks", 0),
        ("shift_weeks", -156),
        ("shift_weeks", 156.5),
        ("account_ref", "xm-demo-a"),
        ("instruments", []),
        ("instruments", [{"symbol": "EURUSD", "point": "0.00001"}] * 2),
        ("instruments", [{"symbol": "EURUSD", "point": "0"}]),
        ("datasets", {}),
        ("datasets", {"M15": {"dataset_id": "../sim", "version": "1.0.0", "content_sha256": "0" * 64}}),
        ("datasets", {"M15": {"dataset_id": "sim-x", "version": "1.0.0", "content_sha256": "98998941"}}),
        ("data_origin", "SIMULATED"),
    ],
)
def test_an_unsafe_market_is_refused(tmp_path: Path, key: str, value: Any) -> None:
    with pytest.raises(ConfigError):
        load_simulation_market(written(tmp_path, {**raw(), key: value}))


# --- le producteur lit ce marché --------------------------------------------------------------------------------------


@pytest.fixture
def market(tmp_path: Path) -> SimulationMarket:
    """Même fichier que celui livré, sur un petit jeu."""
    parameters = SimulationParameters(
        symbol="EURUSD",
        timeframe="M15",
        start=datetime(2023, 12, 17, 22, tzinfo=UTC),
        bars=960,
        initial_price=Decimal("1.05000"),
        digits=5,
        spread_points=9,
        regimes=(VolatilityRegime(label="calm", annual_volatility=0.08, mean_duration_bars=500),),
        session="new_york_17",
    )
    descriptor, _ = generate_simulated(
        DatasetCatalog(tmp_path / "sim"),
        parameters,
        seed=3,
        dataset_id="sim-small",
        version="1.0.0",
        title="Jeu fictif",
        clock=FixedClock(NOW),
    )
    item = {"dataset_id": "sim-small", "version": "1.0.0", "content_sha256": descriptor.content_sha256}
    values = {**raw(), "root": str(tmp_path / "sim"), "datasets": {"M15": item}}
    return load_simulation_market(written(tmp_path, values))


def no_engine(*_: Any) -> Any:
    return None


def test_the_producer_reads_the_shifted_bars_of_the_market(market: SimulationMarket) -> None:
    bars = open_market_bars(market, FixedClock(NOW))
    assert isinstance(bars, ShiftedBars) and bars.data_origin is DataOrigin.SIMULATED
    (last,) = bars.closed_bars("EURUSD", "M15", until=NOW, count=1)
    assert last.open_time_utc == NOW - timedelta(minutes=15)


def test_the_producer_refuses_another_dataset_than_the_configured_one(market: SimulationMarket) -> None:
    other = market.datasets["M15"].model_copy(update={"content_sha256": "0" * 64})
    changed = market.model_copy(update={"datasets": {"M15": other}})
    config = load_strategy_sim_config(STRATEGY).model_copy(update={"market": changed})
    with pytest.raises(DatasetBarsError, match="empreinte"):
        open_producer(config, SESSION, FixedClock(NOW), open_engine=no_engine)


def test_the_market_file_gives_data_only() -> None:
    """Il n'ouvre rien : la racine de la stratégie, qui le lit, ne peut pas atteindre les cotations par lui."""
    source = (OPS.parents[1] / "src" / "traderia" / "config" / "simulation_market.py").read_text(encoding="utf-8")
    assert "traderia.storage" not in source and "simulated_quotes" not in source
