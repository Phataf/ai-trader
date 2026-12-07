"""Scénarios de coûts du backtest : brut, réaliste et majorés (plan 2.3 § 2.4).

- ``GROSS`` : aucun coût (spread nul, ni commission, ni glissement, ni swap) ; mesure le signal seul, jamais un
  résultat atteignable ; rendu dans ``ExperimentResult.metrics["gross"]``.
- ``REALISTIC`` : coûts estimés (paramètres d'instrument), multiplicateurs neutres : la performance **nette**.
- ``SPREAD_STRESS`` : spreads multipliés (au moins × 1,5).
- ``COST_MARKUP`` : tous les coûts majorés (au moins + 25 %) : spread, commission, glissement, swap débiteur ; un
  swap créditeur est diminué d'autant (jamais inversé).
- ``COMBINED_STRESS`` : les deux.

Chaque scénario est une simulation complète : un spread plus large peut déclencher un stop plus tôt ou laisser un
ordre limite non exécuté. Les décisions de la stratégie ne voient jamais les coûts du scénario.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Final, Literal

from traderia.core.contracts.lab import CostScenario, CostStress

from .instruments import InstrumentParameters

RunScenario = Literal["GROSS", "REALISTIC", "SPREAD_STRESS", "COST_MARKUP", "COMBINED_STRESS"]
ONE: Final = Decimal(1)
ZERO: Final = Decimal(0)


@dataclass(frozen=True, slots=True)
class ScenarioCosts:
    """Multiplicateurs d'un scénario ; ``costs_enabled`` à faux pour le brut."""

    name: RunScenario
    spread_multiplier: Decimal
    cost_markup: Decimal
    costs_enabled: bool = True

    @property
    def contract_scenario(self) -> CostScenario | None:
        return None if self.name == "GROSS" else self.name

    def spread_points(self, parameters: InstrumentParameters, bar_spread_points: int) -> Decimal:
        """Spread appliqué : celui de la barre, au moins le plancher déclaré ou mesuré, multiplié et majoré."""
        if not self.costs_enabled:
            return ZERO
        base = max(Decimal(bar_spread_points), parameters.spread_floor_points.value)
        return base * self.spread_multiplier * (ONE + self.cost_markup)

    def slippage_points(self, parameters: InstrumentParameters) -> Decimal:
        if not self.costs_enabled:
            return ZERO
        return parameters.slippage_points.value * (ONE + self.cost_markup)

    def commission(self, parameters: InstrumentParameters, volume: Decimal) -> Decimal:
        """Commission d'un côté (ouverture ou fermeture) pour ``volume`` lots, devise du compte."""
        if not self.costs_enabled:
            return ZERO
        return parameters.commission_per_lot_per_side.value * volume * (ONE + self.cost_markup)

    def swap(self, raw_money: Decimal) -> Decimal:
        """Swap d'une nuit (positif = crédit) : débit majoré, crédit diminué, jamais inversé."""
        if not self.costs_enabled:
            return ZERO
        if raw_money < 0:
            return raw_money * (ONE + self.cost_markup)
        return max(ZERO, raw_money * (ONE - self.cost_markup))


GROSS: Final = ScenarioCosts("GROSS", ONE, ZERO, costs_enabled=False)
REALISTIC: Final = ScenarioCosts("REALISTIC", ONE, ZERO)


def scenarios(stress: CostStress) -> tuple[ScenarioCosts, ...]:
    """Brut, réaliste et les trois scénarios majorés imposés par la spécification (planchers du contrat)."""
    return (
        GROSS,
        REALISTIC,
        ScenarioCosts("SPREAD_STRESS", stress.spread_multiplier, ZERO),
        ScenarioCosts("COST_MARKUP", ONE, stress.cost_markup),
        ScenarioCosts("COMBINED_STRESS", stress.spread_multiplier, stress.cost_markup),
    )
