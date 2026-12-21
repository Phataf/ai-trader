"""Assemblage du producteur : la base d'abord, vérifiée, puis les barres, la stratégie et le livre prudent."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Final

from sqlalchemy import Engine

from traderia.config.simulation_market import SimulationMarket
from traderia.config.strategy_sim import DEFAULT_STRATEGY_SIM_PATH, StrategySimConfig, load_strategy_sim_config
from traderia.core.contracts import DataOrigin, TradingMode
from traderia.core.ports import BarSource, Clock, SystemClock
from traderia.observability.logging import configure_logging, get_logger
from traderia.storage.dataset_bars import DatasetBars
from traderia.storage.db.intents import PgIntentPublisher
from traderia.storage.db.records import ContractStore
from traderia.storage.db.settings import DatabaseSettings
from traderia.storage.db.simulation import open_simulation_engine
from traderia.storage.shifted_bars import ShiftedBars
from traderia.strategies import STRATEGIES, IntentContext, build_strategy
from traderia.strategies.producer import IntentProducer

SERVICE: Final = "traderia-strategy-sim"
ROLE: Final = "tia_strategy"


def _engine(settings: DatabaseSettings, role: str) -> Engine:
    return open_simulation_engine(settings, role)


def open_market_bars(market: SimulationMarket, clock: Clock) -> BarSource:
    """Barres du jeu commun, à l'empreinte exigée, rejouées à l'heure réelle."""
    return ShiftedBars(DatasetBars(market.directories, clock, content=market.content), market.shift_weeks)


def open_producer(
    config: StrategySimConfig,
    clock: Clock,
    *,
    open_engine: Callable[[DatabaseSettings, str], Engine] = _engine,
    open_bars: Callable[[SimulationMarket, Clock], BarSource] = open_market_bars,
) -> IntentProducer:
    """Le livre prudent reprend les intentions encore valables déjà publiées, relues dans la base. Une série que lit
    la stratégie et qui manque refuse le démarrage."""
    engine = open_engine(config.database, ROLE)
    source = open_bars(config.market, clock)
    now = clock.now()
    spec = STRATEGIES[config.strategy_id].definition.specification(
        version=config.strategy_version, created_at=now, created_by="DEVELOPER", parameters=config.strategy_parameters
    )
    context = IntentContext(config.account_ref, TradingMode.DEMO, DataOrigin.SIMULATED)
    producer = IntentProducer(
        build_strategy(spec, context),
        source,
        PgIntentPublisher(engine, clock),
        clock,
        symbols=list(config.market.points),
        points=config.market.points,
        published=ContractStore(engine).intent_history(config.account_ref, since=now, now=now).intents,
    )
    producer.check_series()
    return producer


def run(producer: IntentProducer, poll_seconds: int, *, sleep: Callable[[float], None] = time.sleep) -> None:
    """Une passe, une attente, sans fin. Un échec remonte et arrête le processus : aucune reprise silencieuse."""
    log = get_logger(SERVICE)
    while True:
        for intent in producer.step():
            log.info(
                "intent_published",
                intent_id=str(intent.intent_id),
                symbol=intent.symbol,
                side=intent.side.value,
                data_origin=intent.data_origin.value,
            )
        sleep(poll_seconds)


def main() -> None:
    """``traderia-strategy-sim [configuration]``. Ne vise que la base de simulation ; tout écart refuse le démarrage."""
    configure_logging(service=SERVICE)
    path = Path(sys.argv[1]) if sys.argv[1:] else DEFAULT_STRATEGY_SIM_PATH
    config = load_strategy_sim_config(path)
    producer = open_producer(config, SystemClock())
    get_logger(SERVICE).info("producer_started", strategy_id=config.strategy_id, account_ref=config.account_ref)
    run(producer, config.poll_seconds)


__all__ = ["main", "open_market_bars", "open_producer", "run"]
