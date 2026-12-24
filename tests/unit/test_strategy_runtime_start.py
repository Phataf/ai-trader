"""La racine du producteur démarre sur de vrais jeux, M15 et D1, et publie sans base (dépôt en mémoire).

Le même démarrage sous ``tia_strategy`` est dans ``tests/integration/test_pg_strategy_start.py``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.strategy_start_support import OPS, SESSION, START, SteppingClock, run_until, small_configuration
from traderia.config.loading import ConfigError
from traderia.config.simulation_session import SimulationSession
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
        self.read: list[str] = []

    def publish(self, intent: TradeIntent) -> None:
        self.published.append(intent)

    def live_intents(self, account_ref: str, **_: Any) -> tuple[TradeIntent, ...]:
        self.read.append(account_ref)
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
    producer = root.open_producer(config, SESSION, clock, open_engine=no_engine)
    done = run_until(producer, clock, lambda _: False)
    assert done and done == memory.published
    assert {(i.mode, i.data_origin, i.symbol) for i in done} == {(TradingMode.DEMO, DataOrigin.SIMULATED, "EURUSD")}
    assert {i.account_ref for i in done} == {SESSION.account_ref}
    assert all(START <= i.created_at < i.expires_at for i in done)


def test_without_its_daily_series_the_producer_refuses_to_start(tmp_path: Path, memory: Memory) -> None:
    config = small_configuration(tmp_path, daily=False)
    with pytest.raises(DatasetBarsError, match="aucun jeu pour l'unité D1"):
        root.open_producer(config, SESSION, SteppingClock(), open_engine=no_engine)
    assert memory.published == []


def test_the_intents_carry_the_session_and_the_bars_keep_their_own_account(tmp_path: Path, memory: Memory) -> None:
    """Deux sessions sur le même marché : mêmes décisions, comptes et identifiants différents."""
    config = small_configuration(tmp_path)
    seen = []
    for name in ("sim-s01", "sim-s02"):
        clock = SteppingClock()
        producer = root.open_producer(config, SimulationSession(account_ref=name), clock, open_engine=no_engine)
        (first,) = run_until(producer, clock, bool)
        assert first.account_ref == name
        seen.append(first)
    assert memory.read == ["sim-s01", "sim-s02"]  # chacune ne relit que ses propres intentions
    assert (seen[0].created_at, seen[0].side) == (seen[1].created_at, seen[1].side)
    assert seen[0].intent_id != seen[1].intent_id
    (bar,) = root.open_market_bars(config.market, SteppingClock()).closed_bars("EURUSD", "M15", until=START, count=1)
    assert bar.account_ref == "sim-lab"  # celui du jeu, jamais celui d'une session


# --- ligne de commande ------------------------------------------------------------------------------------------------


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    """Ce que ``main`` ouvre, sans base ni boucle."""
    calls: list[tuple[str, str]] = []

    def open_producer(config: StrategySimConfig, session: SimulationSession, _: Any) -> None:
        calls.append((config.strategy_id, session.account_ref))

    monkeypatch.setattr(root, "open_producer", open_producer)
    monkeypatch.setattr(root, "run", lambda *_: None)
    return calls


def test_the_command_opens_the_session_of_its_argument(
    monkeypatch: pytest.MonkeyPatch, opened: list[tuple[str, str]]
) -> None:
    configuration = str(OPS / "strategy-sim.yaml")
    monkeypatch.setattr("sys.argv", ["traderia-strategy-sim", str(OPS / "sessions" / "sim-s01.yaml"), configuration])
    root.main()
    assert opened == [("trend-breakout", "sim-s01")]


def test_the_command_refuses_to_start_without_a_session(
    monkeypatch: pytest.MonkeyPatch, opened: list[tuple[str, str]], tmp_path: Path
) -> None:
    monkeypatch.setattr("sys.argv", ["traderia-strategy-sim"])
    with pytest.raises(SystemExit) as refused:
        root.main()
    assert refused.value.code == 2
    monkeypatch.setattr("sys.argv", ["traderia-strategy-sim", str(tmp_path / "sim-s01.yaml")])
    with pytest.raises(ConfigError):
        root.main()
    assert opened == []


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
    context = IntentContext(SESSION.account_ref, TradingMode.DEMO, DataOrigin.SIMULATED)
    return tuple(build_strategy(spec, context).timeframes)
