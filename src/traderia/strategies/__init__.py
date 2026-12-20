"""Bibliothèque de stratégies déterministes (lot 1 pour XAU-ORB, puis lot 2).

Chaque stratégie est versionnée, aux règles figées, et ne produit que des TradeIntent. Aucune ne calcule de taille
définitive.

Jalon 2.5, incrément 2 : composants purs (``components``), composition gardée (``composition``), deux familles de
recherche (``trend_breakout``, ``mean_reversion``). Ce paquet ne dépend que de ``traderia.core``. Exécuter une
stratégie d'ici n'est jamais une admission ni une qualification : son statut vit dans le journal de la bibliothèque.

Parcours C : les ordres de recette technique (``acceptance``), un plan fixé d'avance qui n'est ni une stratégie de la
bibliothèque ni une candidate ; ils sont absents de ``STRATEGIES``.
"""

from __future__ import annotations

from collections.abc import Mapping
from types import MappingProxyType
from typing import Final

from traderia.core.contracts.lab import StrategySpec

from .acceptance import (
    ACCEPTANCE_STRATEGY_ID,
    AcceptanceBook,
    AcceptanceBookError,
    AcceptanceOrders,
    AcceptancePlan,
    AcceptancePlanError,
    BookItem,
)
from .composition import (
    CompositionError,
    DeterministicStrategy,
    ExposureReader,
    IntentContext,
    MarketReader,
    StrategyDataError,
    StrategyDefinition,
    composition_refusals,
)
from .mean_reversion import MEAN_REVERSION, MeanReversion
from .trend_breakout import TREND_BREAKOUT, TrendBreakout

STRATEGIES: Final[Mapping[str, type[DeterministicStrategy]]] = MappingProxyType(
    {cls.definition.strategy_id: cls for cls in (TrendBreakout, MeanReversion)}
)
"""Stratégies exécutables, par identifiant."""


def build_strategy(spec: StrategySpec, context: IntentContext) -> DeterministicStrategy:
    """Stratégie exécutable décrite par ``spec``. Refus si le code présent n'exécute pas exactement cette version."""
    found = STRATEGIES.get(spec.strategy_id)
    if found is None:
        raise CompositionError([f"stratégie {spec.strategy_id} sans code exécutable"])
    return found(spec, context)


__all__ = [
    "ACCEPTANCE_STRATEGY_ID",
    "MEAN_REVERSION",
    "STRATEGIES",
    "TREND_BREAKOUT",
    "AcceptanceBook",
    "AcceptanceBookError",
    "AcceptanceOrders",
    "AcceptancePlan",
    "AcceptancePlanError",
    "BookItem",
    "CompositionError",
    "DeterministicStrategy",
    "ExposureReader",
    "IntentContext",
    "MarketReader",
    "MeanReversion",
    "StrategyDataError",
    "StrategyDefinition",
    "TrendBreakout",
    "build_strategy",
    "composition_refusals",
]
