"""Présente une version de la bibliothèque au moteur de backtest : même objet que partout ailleurs, seul le contexte
des intentions change (``sim-backtest``, ``DEMO``, ``SIMULATED``)."""

from __future__ import annotations

from typing import Final

from traderia.core.contracts import DataOrigin, TradingMode
from traderia.core.contracts.lab import StrategySpec
from traderia.lab.backtest.strategy import BACKTEST_ACCOUNT, StrategyFactory
from traderia.strategies import IntentContext, build_strategy

BACKTEST_CONTEXT: Final = IntentContext(
    account_ref=BACKTEST_ACCOUNT, mode=TradingMode.DEMO, data_origin=DataOrigin.SIMULATED
)


def library_factory(spec: StrategySpec) -> StrategyFactory:
    """Fabrique pour ``BacktestRequest``. Le refus éventuel est immédiat, avant toute expérience. La graine ne sert
    pas : une stratégie de la bibliothèque ne tire rien au hasard."""
    build_strategy(spec, BACKTEST_CONTEXT)
    return lambda _seed: build_strategy(spec, BACKTEST_CONTEXT)
