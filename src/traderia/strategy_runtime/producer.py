"""Assemblage du producteur : la base d'abord, vérifiée, puis les barres, la stratégie et le livre prudent."""

from __future__ import annotations

import argparse
import time
from collections.abc import Callable
from pathlib import Path
from typing import Final

from sqlalchemy import Engine

from traderia.config.loading import ConfigError
from traderia.config.simulation_market import SimulationMarket
from traderia.config.simulation_session import SimulationSession, load_simulation_session
from traderia.config.strategy_sim import DEFAULT_STRATEGY_SIM_PATH, StrategySimConfig, load_strategy_sim_config
from traderia.core.contracts import DataOrigin, TradingMode
from traderia.core.ports import BarSource, Clock, SystemClock
from traderia.observability.console import (
    SESSION_JOURNALS,
    JournalUnavailableError,
    UnblockedConsole,
    active_console,
    unblocked_console,
)
from traderia.observability.logging import configure_logging, get_logger
from traderia.storage.dataset_bars import DatasetBars, DatasetBarsError
from traderia.storage.db.intents import PgIntentPublisher
from traderia.storage.db.records import ContractStore
from traderia.storage.db.settings import DatabaseSettings
from traderia.storage.db.simulation import SimulationDatabaseRefusedError, open_simulation_engine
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
    session: SimulationSession,
    clock: Clock,
    *,
    open_engine: Callable[[DatabaseSettings, str], Engine] = _engine,
    open_bars: Callable[[SimulationMarket, Clock], BarSource] = open_market_bars,
) -> IntentProducer:
    """Publie sous le compte de la session ; les barres gardent celui qui les a générées. Le livre prudent reprend les
    intentions de ce compte encore valables, relues dans la base. Une série que lit la stratégie et qui manque refuse
    le démarrage."""
    engine = open_engine(config.database, ROLE)
    source = open_bars(config.market, clock)
    now = clock.now()
    spec = STRATEGIES[config.strategy_id].definition.specification(
        version=config.strategy_version, created_at=now, created_by="DEVELOPER", parameters=config.strategy_parameters
    )
    context = IntentContext(session.account_ref, TradingMode.DEMO, DataOrigin.SIMULATED)
    producer = IntentProducer(
        build_strategy(spec, context),
        source,
        PgIntentPublisher(engine, clock),
        clock,
        symbols=list(config.market.points),
        points=config.market.points,
        published=ContractStore(engine).live_intents(session.account_ref, now=now),
    )
    producer.check_series()
    return producer


def _require_journal() -> None:
    """Le journal ne s'écrit plus, ou le disque est presque plein : le producteur s'arrête avant la passe suivante, donc
    plus aucune intention ne se publie."""
    console = active_console()
    code = None if console is None else console.entries_held()
    if code is not None:
        raise JournalUnavailableError(f"journal du producteur non écrit ({code})")


def run(producer: IntentProducer, poll_seconds: int, *, sleep: Callable[[float], None] = time.sleep) -> None:
    """Une passe, une attente, sans fin. Un échec remonte et arrête le processus : aucune reprise silencieuse."""
    log = get_logger(SERVICE)
    while True:
        _require_journal()
        for intent in producer.step():
            log.info(
                "intent_published",
                intent_id=str(intent.intent_id),
                symbol=intent.symbol,
                side=intent.side.value,
                data_origin=intent.data_origin.value,
            )
        sleep(poll_seconds)


_REFUSALS: Final = (ConfigError, DatasetBarsError, JournalUnavailableError, SimulationDatabaseRefusedError)


def main() -> None:
    """``traderia-strategy-sim session [configuration]``. Ne vise que la base de simulation ; tout écart refuse le
    démarrage, comme une session absente. Le producteur n'attend jamais son écran."""
    with unblocked_console(told=_REFUSALS) as console:
        _produce(console)


def _keep_journal(console: UnblockedConsole, session: SimulationSession, clock: Clock) -> None:
    """Sans le dossier de la simulation, aucun service ne peut tourner ici : le producteur le dit et n'écrit aucun
    fichier."""
    if not SESSION_JOURNALS.parent.is_dir():
        get_logger(SERVICE).warning("producer_without_journal")
        return
    console.keep_in(
        SESSION_JOURNALS / f"{session.account_ref}-producteur.log",
        title=f"{SERVICE}, session {session.account_ref}",
        at=clock.now(),
    )


def _produce(console: UnblockedConsole) -> None:
    parser = argparse.ArgumentParser(prog=SERVICE, description="Producteur de stratégie, en simulation seulement.")
    parser.add_argument(
        "session", type=Path, help="fichier de la session, par exemple config/ops/sessions/sim-s01.yaml"
    )
    parser.add_argument("configuration", type=Path, nargs="?", default=DEFAULT_STRATEGY_SIM_PATH)
    arguments = parser.parse_args()
    configure_logging(service=SERVICE, scrubber=console.scrubber)
    session = load_simulation_session(arguments.session)
    _keep_journal(console, session, SystemClock())
    config = load_strategy_sim_config(arguments.configuration)
    producer = open_producer(config, session, SystemClock())
    get_logger(SERVICE).info("producer_started", strategy_id=config.strategy_id, account_ref=session.account_ref)
    run(producer, config.poll_seconds)


__all__ = ["main", "open_market_bars", "open_producer", "run"]
