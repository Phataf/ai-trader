"""Réglages du service simulé et sessions déclarées : un écart avec le producteur ou le marché refuse."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.factories import NOW
from tests.simulated_service_support import ROOT
from traderia.config.accounts import simulated_login
from traderia.config.loading import ConfigError
from traderia.config.simulation_control import load_simulation_control
from traderia.config.simulation_market import load_simulation_market
from traderia.config.simulation_service import declared_sessions, load_declared_session, load_simulation_service
from traderia.config.strategy_sim import load_strategy_sim_config
from traderia.core.contracts import DataOrigin, TradingMode
from traderia.runtime.simulated_broker import fake_symbols
from traderia.runtime.simulated_facts import SimulatedFactsRefusedError
from traderia.strategies import STRATEGIES, IntentContext, build_strategy

pytestmark = pytest.mark.unit

OPS = ROOT / "config/ops"
SHIPPED = OPS / "simulation-service.yaml"


def changed(folder: Path, change: dict[str, Any], *, broker: dict[str, Any] | None = None) -> Path:
    values = yaml.safe_load(SHIPPED.read_text(encoding="utf-8"))
    values.update(change)
    values["broker"]["symbols"][0].update(broker or {})
    path = folder / "service.yaml"
    path.write_text(yaml.safe_dump(values), encoding="utf-8")
    return path


def test_the_declared_strategy_is_exactly_the_one_the_producer_runs() -> None:
    """Identifiant, version, empreintes et horizon : le moindre écart refuserait chaque entrée."""
    producer, declared = load_strategy_sim_config(OPS / "strategy-sim.yaml"), load_simulation_service(SHIPPED).strategy
    spec = STRATEGIES[producer.strategy_id].definition.specification(
        version=producer.strategy_version,
        created_at=NOW,
        created_by="DEVELOPER",
        parameters=producer.strategy_parameters,
    )
    built = build_strategy(spec, IntentContext("sim-s01", TradingMode.DEMO, DataOrigin.SIMULATED))
    ref = built.ref
    assert (declared.strategy_id, declared.version) == (ref.strategy_id, ref.strategy_version)
    assert (declared.artifact_sha256, declared.config_sha256) == (ref.artifact_sha256, ref.config_sha256)
    assert declared.horizon is ref.horizon


@pytest.mark.parametrize("change", [{"stop_wait_seconds": 29}, {"stop_wait_seconds": 3601}, {"inconnu": 1}])
def test_a_value_out_of_bounds_or_unknown_is_refused(tmp_path: Path, change: dict[str, Any]) -> None:
    with pytest.raises(ConfigError):
        load_simulation_service(changed(tmp_path, change))


@pytest.mark.parametrize("change", [{"volume_min": 0.01}, {"volume_min": "0.001"}, {"margin_per_lot": "0"}])
def test_an_inexact_or_unordered_quantity_is_refused(tmp_path: Path, change: dict[str, Any]) -> None:
    with pytest.raises(ConfigError):
        load_simulation_service(changed(tmp_path, {}, broker=change))


def test_the_shipped_files_describe_the_same_symbols() -> None:
    market, control = (
        load_simulation_market(OPS / "simulation-market.yaml"),
        load_simulation_control(OPS / "simulation-control.yaml"),
    )
    (symbol,) = fake_symbols(load_simulation_service(SHIPPED).broker, points=market.points, control=control)
    assert (symbol.info.name, symbol.info.point) == ("EURUSD", Decimal("0.00001"))
    assert symbol.commission_per_lot == control.costs[0].commission_per_lot


@pytest.mark.parametrize("points", [{"EURUSD": Decimal("0.0001")}, {"GBPUSD": Decimal("0.00001")}, {}])
def test_a_disagreement_with_the_market_refuses_the_broker(points: dict[str, Decimal]) -> None:
    control = load_simulation_control(OPS / "simulation-control.yaml")
    with pytest.raises(SimulatedFactsRefusedError, match="courtier factice"):
        fake_symbols(load_simulation_service(SHIPPED).broker, points=points, control=control)


# --- sessions déclarées -----------------------------------------------------------------------------------------------


def test_the_shipped_sessions_are_declared_and_loaded_from_their_folder() -> None:
    names = declared_sessions(OPS / "sessions")
    assert "sim-s01" in names
    for name in names:
        assert load_declared_session(OPS / "sessions" / f"{name}.yaml", OPS / "sessions").account_ref == name


def test_a_session_file_stored_elsewhere_is_refused(tmp_path: Path) -> None:
    """L'arrêt d'urgence de la simulation ne la nommerait pas."""
    path = tmp_path / "sim-s01.yaml"
    path.write_text("account_ref: sim-s01\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="fichier de session hors de"):
        load_declared_session(path, OPS / "sessions")


def test_a_folder_without_a_session_is_refused(tmp_path: Path) -> None:
    (tmp_path / "sim-s00.yaml").write_text("", encoding="utf-8")
    for folder in (tmp_path, tmp_path / "absent"):
        with pytest.raises(ConfigError, match="aucune session déclarée"):
            declared_sessions(folder)


def test_the_fictitious_number_is_the_rank_of_the_session() -> None:
    assert (simulated_login("sim-s01"), simulated_login("sim-s99")) == (1, 99)
    for name in ("sim-s00", "sim-fake", "xm-demo-a", "sim-s1"):
        with pytest.raises(ValueError, match="nom de session"):
            simulated_login(name)
