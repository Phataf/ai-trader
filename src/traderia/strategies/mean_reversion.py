"""Retour à la moyenne : clôture éloignée de la moyenne des barres précédentes, objectif à cette moyenne.

Famille de recherche décidée par le propriétaire le 2026-12-08. Les valeurs par défaut sont un point de départ du
domaine, choisies sans aucun résultat ; elles n'affirment aucun avantage. Une seule entrée par exposition : si le prix
s'éloigne encore, le stop serveur ferme ; jamais de seconde entrée à la baisse.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import ClassVar, Final, cast

from traderia.core.contracts import Bar, Side, StrategyHorizon
from traderia.core.contracts.lab import ParameterBound
from traderia.core.contracts.market import Timeframe

from .components import deviation, mean_close
from .composition import DeterministicStrategy, MarketReader, Proposal, StrategyDefinition

MEAN_REVERSION: Final = StrategyDefinition(
    strategy_id="mean-reversion",
    family="mean-reversion",
    description="Entrée contre un écart extrême à la moyenne des barres précédentes, objectif à cette moyenne.",
    component_ids=("deviation-extension", "single-market-entry", "deviation-stop", "mean-target"),
    parameter_space=(
        ParameterBound(name="timeframe", kind="CHOICE", choices=("M15", "H1"), description="unité de décision"),
        ParameterBound(name="lookback", kind="INT", low=10, high=60, step=10, description="barres de la moyenne"),
        ParameterBound(
            name="entry_deviations", kind="FLOAT", low=1.5, high=3.0, step=0.5, description="écart d'entrée"
        ),
        ParameterBound(name="stop_deviations", kind="FLOAT", low=1.0, high=3.0, step=0.5, description="stop"),
    ),
    defaults={"timeframe": "H1", "lookback": 20, "entry_deviations": 2.0, "stop_deviations": 2.0},
    universe_rule="symboles de la vue, chacun traité seul",
    entry_rules=(
        "À la clôture d'une barre : achat au marché si la clôture est à au moins entry_deviations écarts types sous la "
        "moyenne des lookback barres précédentes ; vente symétrique. Aucune entrée avec une exposition ouverte sur le "
        "symbole, ni sans historique complet."
    ),
    exit_rules="Objectif serveur à la moyenne lue à l'entrée, ou stop serveur.",
    stop_rule=(
        "stop serveur à stop_deviations écarts types au-delà de la cotation exécutable lue à la décision (demande pour "
        "un achat, offre pour une vente), jamais déplacé ; sans cotation à jour, ou si elle a déjà atteint la moyenne, "
        "aucune entrée"
    ),
    horizon=StrategyHorizon.INTRADAY,
    typical_holding="de quelques heures à un jour",
)


class MeanReversion(DeterministicStrategy):
    definition: ClassVar[StrategyDefinition] = MEAN_REVERSION
    module_file: ClassVar[str] = "mean_reversion.py"

    @property
    def timeframe(self) -> Timeframe:
        return cast(Timeframe, self.spec.parameters["timeframe"])

    @property
    def history(self) -> int:
        return int(self.number("lookback")) + 1

    def propose(self, view: MarketReader, symbol: str, bars: Sequence[Bar]) -> Proposal | None:
        previous, close = bars[:-1], bars[-1].close
        mean, spread = mean_close(previous), deviation(previous)
        gap = abs(close - mean)
        if spread == 0 or gap < self.number("entry_deviations") * spread:
            return None
        return Proposal(
            side=Side.BUY if close < mean else Side.SELL,
            stop_distance=self.number("stop_deviations") * spread,
            target_distance=None,
            target_price=mean,  # niveau absolu : la moyenne lue à la décision, quelle que soit la cotation
            rationale=f"clôture {close} à {gap / spread:.2f} écarts types de la moyenne de {len(previous)} barres",
            anchor="EXECUTION",
        )
