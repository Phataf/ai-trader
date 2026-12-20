"""Cassure de tendance : clôture hors du canal des barres précédentes, dans le sens de la tendance journalière.

Famille de recherche décidée par le propriétaire le 2026-12-08. Les valeurs par défaut sont un point de départ du
domaine, choisies sans aucun résultat ; elles n'affirment aucun avantage.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from typing import ClassVar, Final, cast

from traderia.core.contracts import Bar, Side, StrategyHorizon
from traderia.core.contracts.lab import ParameterBound
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import TIMEFRAME_SECONDS

from .components import DAY, MAX_CLOSED_DAYS, average_range, channel, direction, missing_days, traded_since
from .composition import DeterministicStrategy, MarketReader, Proposal, StrategyDefinition

TREND_TIMEFRAME: Final[Timeframe] = "D1"

TREND_BREAKOUT: Final = StrategyDefinition(
    strategy_id="trend-breakout",
    family="trend-breakout",
    description="Cassure du canal des barres précédentes, filtrée par le sens des clôtures journalières.",
    component_ids=("channel-breakout", "daily-trend", "single-market-entry", "range-stop", "range-target"),
    parameter_space=(
        ParameterBound(name="timeframe", kind="CHOICE", choices=("M15", "H1"), description="unité de décision"),
        ParameterBound(name="lookback", kind="INT", low=10, high=60, step=10, description="barres du canal"),
        ParameterBound(name="trend_lookback", kind="INT", low=3, high=15, step=3, description="jours de la tendance"),
        ParameterBound(name="stop_ranges", kind="FLOAT", low=1.0, high=3.0, step=0.5, description="stop"),
        ParameterBound(name="target_ranges", kind="FLOAT", low=1.5, high=6.0, step=0.5, description="objectif"),
    ),
    defaults={"timeframe": "H1", "lookback": 20, "trend_lookback": 6, "stop_ranges": 2.0, "target_ranges": 3.0},
    universe_rule="symboles de la vue, chacun traité seul",
    entry_rules=(
        "À la clôture d'une barre : achat au marché si la clôture dépasse le plus haut des lookback barres précédentes "
        "et si la clôture journalière a monté sur trend_lookback jours ; vente symétrique. Aucune entrée avec une "
        "exposition ouverte sur le symbole, ni sans historique complet, ni si une barre journalière manque : "
        "journée close où l'unité de décision a des barres, ou plus de 4 journées de suite sans barre journalière. "
        "Aucune entrée sans cotation exécutable à l'instant de la décision."
    ),
    exit_rules=(
        "Objectif serveur à target_ranges amplitudes moyennes de la cotation exécutable à la décision (demande pour un "
        "achat, offre pour une vente), ou stop serveur."
    ),
    stop_rule=(
        "stop serveur à stop_ranges amplitudes moyennes des lookback barres précédentes, compté depuis la cotation "
        "exécutable à la décision, jamais déplacé"
    ),
    horizon=StrategyHorizon.INTRADAY,
    typical_holding="de quelques heures à quelques jours",
)


class TrendBreakout(DeterministicStrategy):
    definition: ClassVar[StrategyDefinition] = TREND_BREAKOUT
    module_file: ClassVar[str] = "trend_breakout.py"

    @property
    def timeframe(self) -> Timeframe:
        return cast(Timeframe, self.spec.parameters["timeframe"])

    @property
    def timeframes(self) -> tuple[Timeframe, ...]:
        return (self.timeframe, TREND_TIMEFRAME)

    @property
    def history(self) -> int:
        return int(self.number("lookback")) + 1

    def propose(self, view: MarketReader, symbol: str, bars: Sequence[Bar]) -> Proposal | None:
        previous, close = bars[:-1], bars[-1].close
        high, low = channel(previous)
        if low <= close <= high:
            return None
        side, level = (Side.BUY, high) if close > high else (Side.SELL, low)
        days = self.read(view, symbol, TREND_TIMEFRAME, int(self.number("trend_lookback")) + 1)
        if days is None or direction(days) != (1 if side is Side.BUY else -1) or not self._current(view, symbol, days):
            return None
        width = average_range(previous)
        return Proposal(
            side=side,
            stop_distance=width * self.number("stop_ranges"),
            target_distance=width * self.number("target_ranges"),
            rationale=f"clôture {close} hors du canal ({level}) de {len(previous)} barres, dans le sens journalier",
            anchor="EXECUTION",
        )

    def _current(self, view: MarketReader, symbol: str, days: Sequence[Bar]) -> bool:
        """La tendance repose sur les dernières journées de marché. Sans calendrier : un week-end ou un jour férié se
        reconnaît à l'absence de barres de décision. Une journée en compte au plus ``DAY / step`` ; une barre de plus
        atteint donc la dernière journée ouverte avant la journée en cours."""
        inside, since = missing_days(days, view.now)
        if max(inside, since) > MAX_CLOSED_DAYS:
            return False
        if since == 0:
            return True
        step = timedelta(seconds=TIMEFRAME_SECONDS[self.timeframe])
        recent = self.read(view, symbol, self.timeframe, DAY // step + 1)
        return recent is not None and not traded_since(days, recent, view.now)
