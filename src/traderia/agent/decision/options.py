"""Options examinées : propositions de stratégies, avec leur preuve mesurée, avant tout avis d'IA."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Final
from uuid import UUID

from traderia.core.contracts.enums import DataOrigin, Side, ValidationStatus
from traderia.core.contracts.intelligence import FactKind, IntelligenceSnapshot
from traderia.core.contracts.orders import StrategyRef

ADMITTED: Final = frozenset({ValidationStatus.DEMO_ADMITTED, ValidationStatus.OFFENSIVE_QUALIFIED})
"""Statut déclaré minimal pour être examiné. Le Risk Engine le recalcule : ceci n'est pas une autorisation."""


@dataclass(frozen=True, slots=True)
class RequiredFact:
    """Fait sans lequel la stratégie n'a pas de sens. Absent, périmé ou en conflit : abstention."""

    kind: FactKind
    name: str
    symbol: str | None = None


@dataclass(frozen=True, slots=True)
class StrategyOption:
    option_id: str
    strategy: StrategyRef
    symbol: str
    side: Side
    stop_loss: Decimal
    take_profit: Decimal
    reward_r: Decimal  # gain visé, en multiples du risque
    cost_r: Decimal  # spread, commission et swap attendus, en multiples du risque
    sample_trades: int
    sample_wins: int
    evidence_origin: DataOrigin
    evidence_until: datetime  # dernière donnée de l'échantillon
    required: tuple[RequiredFact, ...]
    needs_regime: bool = False

    def __post_init__(self) -> None:
        if not 0 <= self.sample_wins <= self.sample_trades or self.sample_trades < 1:
            raise ValueError("échantillon incohérent")
        if not (self.reward_r.is_finite() and self.cost_r.is_finite()) or self.reward_r <= 0 or self.cost_r < 0:
            raise ValueError("gain strictement positif et coûts positifs ou nuls")
        if not self.required:
            raise ValueError("une option nomme au moins un fait nécessaire")

    @property
    def measured_probability(self) -> Decimal:
        return Decimal(self.sample_wins) / Decimal(self.sample_trades)

    def net_expected_r(self, probability: Decimal) -> Decimal:
        """Espérance nette, coûts compris, en multiples du risque."""
        return probability * self.reward_r - (1 - probability) - self.cost_r


@dataclass(frozen=True, slots=True)
class Excerpt:
    """Texte externe montré au modèle comme donnée. Toujours non fiable ; ``source_ref`` est celle du fait cité."""

    source_ref: str
    text: str


@dataclass(frozen=True, slots=True)
class Dossier:
    """Tout ce que voit l'expert : l'instantané, les options, les extraits. Aucun secret, compte, solde ni mandat."""

    snapshot: IntelligenceSnapshot
    options: tuple[StrategyOption, ...]
    excerpts: tuple[Excerpt, ...] = ()

    def __post_init__(self) -> None:
        ids = [o.option_id for o in self.options]
        if len(set(ids)) != len(ids):
            raise ValueError("deux options de même identifiant")
        if any(o.evidence_until > self.snapshot.as_of for o in self.options):
            raise ValueError("anticipation : preuve d'une stratégie postérieure à l'instantané")
        known = {ref for fact in self.snapshot.facts for ref in fact.source_refs}
        if any(e.source_ref not in known for e in self.excerpts):
            raise ValueError("un extrait correspond à un fait de l'instantané")

    @property
    def fact_ids(self) -> frozenset[UUID]:
        return frozenset(f.fact_id for f in self.snapshot.facts)
