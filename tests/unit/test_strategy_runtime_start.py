"""La racine du producteur démarre sur de vrais jeux, M15 et D1, et publie sans base (dépôt en mémoire).

Le même démarrage sous ``tia_strategy`` est dans ``tests/integration/test_pg_strategy_start.py``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.strategy_start_support import OPS, START, SteppingClock, run_until, small_configuration
from traderia.config.strategy_sim import StrategySimConfig, load_strategy_sim_config
from traderia.core.contracts import DataOrigin, TradeIntent, TradingMode
from traderia.storage.dataset_bars import DatasetBarsError
from traderia.strategies import STRATEGIES, IntentContext, build_strategy
from traderia.strategy_runtime import producer as root

pytestmark = pytest.mark.unit


class Memory:
    """Remplace le dépôt et la relecture PostgreSQL."""

    def __init__(self) -> None:
        self.published: list[TradeIntent] = []

    def publish(self, intent: TradeIntent) -> None:
        self.published.append(intent)

    def live_intents(self, *_: Any, **__: Any) -> tuple[TradeIntent, ...]:
        return ()


@pytest.fixture
def memory(monkeypatch: pytest.MonkeyPatch) -> Memory:
    item = Memory()
    monkeypatch.setattr(root, "PgIntentPublisher", lambda *_: item)
    monkeypatch.setattr(root, "ContractStore", lambda *_: item)
    return item


def no_engine(*_: Any) -> Any:
    return None


def test_the_producer_starts_on_both_series_and_publishes(tmp_path: Path, memory: Memory) -> None:
    config, clock = small_configuration(tmp_path), SteppingClock()
    producer = root.open_producer(config, clock, open_engine=no_engine)
    done = run_until(producer, clock, lambda _: False)
    assert done and done == memory.published
    assert {(i.mode, i.data_origin, i.symbol) for i in done} == {(TradingMode.DEMO, DataOrigin.SIMULATED, "EURUSD")}
    assert {i.account_ref for i in done} == {config.account_ref}
    assert all(START <= i.created_at < i.expires_at for i in done)


def test_without_its_daily_series_the_producer_refuses_to_start(tmp_path: Path, memory: Memory) -> None:
    config = small_configuration(tmp_path, daily=False)
    with pytest.raises(DatasetBarsError, match="aucun jeu pour l'unité D1"):
        root.open_producer(config, SteppingClock(), open_engine=no_engine)
    assert memory.published == []


def test_the_shipped_market_names_every_series_the_shipped_strategy_reads() -> None:
    config = load_strategy_sim_config(OPS / "strategy-sim.yaml")
    assert set(needed(config)) <= set(config.market.datasets)


def needed(config: StrategySimConfig) -> tuple[str, ...]:
    spec = STRATEGIES[config.strategy_id].definition.specification(
        version=config.strategy_version,
        created_at=START,
        created_by="DEVELOPER",
        parameters=config.strategy_parameters,
    )
    context = IntentContext(config.account_ref, TradingMode.DEMO, DataOrigin.SIMULATED)
    return tuple(build_strategy(spec, context).timeframes)
