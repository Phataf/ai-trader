"""Racine du producteur de stratégie ``traderia.strategy_runtime`` (ADR 0044, amendement 1) : contrats d'import,
adaptateurs seulement, garde de la base avant toute autre ouverture."""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any

import pytest

from tests.strategy_start_support import SESSION
from tests.unit.test_runtime_root import PACKAGES, SRC, _thresholds, contracts, pyproject
from traderia.config.strategy_sim import StrategySimConfig, load_strategy_sim_config
from traderia.core.ports import SystemClock
from traderia.storage.db.simulation import SimulationDatabaseRefusedError
from traderia.strategy_runtime import open_producer

pytestmark = pytest.mark.unit

ME = "traderia.strategy_runtime"
REPO = Path(__file__).resolve().parents[2]
ALLOWED_IMPORTS = {"core", "config", "storage", "observability", "strategies"}


def sources() -> list[Path]:
    return sorted(p for p in (SRC / "strategy_runtime").rglob("*.py") if "__pycache__" not in p.parts)


def test_twenty_one_contracts_and_the_root_package_exist() -> None:
    assert ME in PACKAGES
    assert len(contracts()) == 21


def test_no_package_may_import_the_strategy_root() -> None:
    """La liste suit les paquets présents : un nouveau paquet oublié fait échouer ce test."""
    against = [c for c in contracts() if c["forbidden_modules"] == [ME]]
    assert len(against) == 1 and against[0]["type"] == "forbidden"
    assert set(against[0]["source_modules"]) == PACKAGES - {ME}


def test_the_strategy_root_reaches_only_five_packages() -> None:
    mine = [c for c in contracts() if c["source_modules"] == [ME]]
    assert len(mine) == 1 and mine[0]["type"] == "forbidden"
    assert set(mine[0]["forbidden_modules"]) == PACKAGES - {ME} - {f"traderia.{name}" for name in ALLOWED_IMPORTS}


def test_the_strategy_root_neither_imports_metatrader_nor_reads_the_vault() -> None:
    metatrader = [c for c in contracts() if c["forbidden_modules"] == ["MetaTrader5"]]
    vault = [c for c in contracts() if c["forbidden_modules"] == ["traderia.vault"]]
    assert len(metatrader) == 1 and ME in metatrader[0]["source_modules"]
    assert len(vault) == 1 and ME in vault[0]["source_modules"]


def test_the_strategy_root_defines_no_threshold_and_no_rule() -> None:
    assert sources()
    for path in sources():
        assert _thresholds(ast.parse(path.read_text(encoding="utf-8"))) == [], path.name


def test_the_only_engine_is_the_guarded_one() -> None:
    """La racine n'ouvre un moteur que par la garde de DEV-SIM, sans pouvoir nommer une autre cible ni un secret."""
    names = {
        node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else node.name
        for path in sources()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Name | ast.Attribute | ast.alias)
    }
    assert "open_simulation_engine" in names
    assert not names & {"make_engine", "create_engine", "SimulationTarget", "SecretStore", "role_password"}


def test_one_entry_point_and_no_other() -> None:
    scripts: dict[str, str] = pyproject()["project"]["scripts"]
    assert {name: target for name, target in scripts.items() if target.startswith(ME)} == {
        "traderia-strategy-sim": f"{ME}:main"
    }


# --- configuration et ordre d'ouverture -------------------------------------------------------------------------------


def config() -> StrategySimConfig:
    return load_strategy_sim_config(REPO / "config" / "ops" / "strategy-sim.yaml")


def test_the_shipped_configuration_targets_dev_sim_in_demo_and_simulated_only() -> None:
    settings = config()
    assert (settings.database.host, settings.database.port, settings.database.database, settings.database.sslmode) == (
        "127.0.0.1",
        5436,
        "traderia_sim",
        "disable",
    )
    assert settings.market.account_ref.startswith("sim-")
    assert not {"mode", "data_origin"} & set(StrategySimConfig.model_fields)  # ni l'un ni l'autre n'est réglable


def test_a_refused_database_stops_everything_before_the_bars_are_read() -> None:
    opened: list[str] = []

    def refused(*_: Any) -> Any:
        opened.append("base")
        raise SimulationDatabaseRefusedError(["port"])

    def bars(*_: Any) -> Any:
        opened.append("barres")
        raise AssertionError("aucune barre ne doit être lue")

    with pytest.raises(SimulationDatabaseRefusedError):
        open_producer(config(), SESSION, SystemClock(), open_engine=refused, open_bars=bars)
    assert opened == ["base"]
