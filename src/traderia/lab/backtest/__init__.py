"""Moteur de backtest événementiel du laboratoire (jalon 2.3).

Barres du catalogue (Parquet et DuckDB) ou générées, vue arrêtée à l'instant (aucune information future), intentions
``TradeIntent`` et ``ManagementIntent`` du noyau, exécution simulée prudente (ordres au marché et en attente, stops
serveur jamais élargis, spreads, commissions, glissement, swaps, marge, tailles et pas de volume, exécutions
partielles, données manquantes), scénarios brut, réaliste et majorés, résultats en R, journal des trades et liaison au
registre du jalon 2.2. Sans MT5, sans modèle d'IA ; référence : ``docs/lab/backtest.md``.
"""

from __future__ import annotations

from traderia.lab.registry.server_day import (
    SERVER_DAY_ENGINE_VERSION,
    TARGET_RULE_ADOPTED_AT,
    TICK_RULES_ENGINE_VERSION,
)

from .costs import GROSS, REALISTIC, RunScenario, ScenarioCosts, scenarios
from .engine import BacktestEngine, SizingPolicy, TargetRule
from .errors import BacktestError, InstrumentParametersError, LookAheadError
from .feed import BarSeries, DataGap, MarketView, QuoteSource, aggregate, build_series, load_dataset_bars
from .histo_report import from_histo_report, read_characteristics
from .instruments import (
    DECLARED_COST_MENTION,
    DECLARED_XM_COST_FIELDS,
    EARLIEST_DEFAULT_ROLLOVER_MINUTE,
    EXECUTION_ONLY_FIELDS,
    ROLLOVER_RULE_ADOPTED_AT,
    DeclaredXmCosts,
    InstrumentParameters,
    MeasuredXmCosts,
    NoXmMeasurement,
    Sourced,
    check_parameters_for_origin,
    check_rollover_minutes,
    cost_assumptions_text,
    declared,
    declared_cost_issues,
    declared_values,
    execution_costs_status,
    execution_prudence_issues,
    from_declared_costs,
    from_symbol_spec,
    prudence_issues,
)
from .metrics import position_results, r_values, summarize, trade_count, trades_digest, write_journal
from .records import OrderEvent, RunOutcome, TradeRecord
from .runner import (
    ENGINE_VERSION,
    EXECUTION_KIND,
    BacktestReport,
    BacktestRequest,
    ExperimentRecorder,
    check_request,
    execution_basis,
    execution_prudence,
    primary_test_metrics,
    read_window,
    run_backtest_experiment,
    target_rule_for,
)
from .sealed import Finalist, SealedSession, run_sealed_session
from .strategy import BACKTEST_ACCOUNT, BacktestStrategy, BookView, PendingView, PositionView, StrategyFactory
from .walkforward import (
    WALK_FORWARD_VERSION,
    PositionObservation,
    WalkForwardReport,
    WalkForwardRequest,
    market_evidence,
    oos_values,
    position_observations,
    rejection_report,
    run_walk_forward_experiment,
)
from .witnesses import BreakoutParameters, BreakoutWitness, RandomWitness, random_witness_factory

__all__ = [
    "BACKTEST_ACCOUNT",
    "DECLARED_COST_MENTION",
    "DECLARED_XM_COST_FIELDS",
    "EARLIEST_DEFAULT_ROLLOVER_MINUTE",
    "ENGINE_VERSION",
    "EXECUTION_KIND",
    "EXECUTION_ONLY_FIELDS",
    "GROSS",
    "REALISTIC",
    "ROLLOVER_RULE_ADOPTED_AT",
    "SERVER_DAY_ENGINE_VERSION",
    "TARGET_RULE_ADOPTED_AT",
    "TICK_RULES_ENGINE_VERSION",
    "WALK_FORWARD_VERSION",
    "BacktestEngine",
    "BacktestError",
    "BacktestReport",
    "BacktestRequest",
    "BacktestStrategy",
    "BarSeries",
    "BookView",
    "BreakoutParameters",
    "BreakoutWitness",
    "DataGap",
    "DeclaredXmCosts",
    "ExperimentRecorder",
    "Finalist",
    "InstrumentParameters",
    "InstrumentParametersError",
    "LookAheadError",
    "MarketView",
    "MeasuredXmCosts",
    "NoXmMeasurement",
    "OrderEvent",
    "PendingView",
    "PositionObservation",
    "PositionView",
    "QuoteSource",
    "RandomWitness",
    "RunOutcome",
    "RunScenario",
    "ScenarioCosts",
    "SealedSession",
    "SizingPolicy",
    "Sourced",
    "StrategyFactory",
    "TargetRule",
    "TradeRecord",
    "WalkForwardReport",
    "WalkForwardRequest",
    "aggregate",
    "build_series",
    "check_parameters_for_origin",
    "check_request",
    "check_rollover_minutes",
    "cost_assumptions_text",
    "declared",
    "declared_cost_issues",
    "declared_values",
    "execution_basis",
    "execution_costs_status",
    "execution_prudence",
    "execution_prudence_issues",
    "from_declared_costs",
    "from_histo_report",
    "from_symbol_spec",
    "load_dataset_bars",
    "market_evidence",
    "oos_values",
    "position_observations",
    "position_results",
    "primary_test_metrics",
    "prudence_issues",
    "r_values",
    "random_witness_factory",
    "read_characteristics",
    "read_window",
    "rejection_report",
    "run_backtest_experiment",
    "run_sealed_session",
    "run_walk_forward_experiment",
    "scenarios",
    "summarize",
    "target_rule_for",
    "trade_count",
    "trades_digest",
    "write_journal",
]
