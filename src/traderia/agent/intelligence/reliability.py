"""Fiabilité d'une source : inconnue par défaut, jamais devinée (orientation du propriétaire du 2026-12-13).

Quarante jours de trading sont un **minimum avant toute estimation**. Les atteindre n'accorde aucune fiabilité : sans
estimation mesurée, elle reste inconnue.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Final

MIN_TRADING_DAYS: Final = 40


@dataclass(frozen=True, slots=True)
class SourceTrackRecord:
    source_id: str
    observed_trading_days: int
    measured: Decimal | None = None  # estimation fondée sur des mesures, jamais une opinion

    def __post_init__(self) -> None:
        if self.observed_trading_days < 0:
            raise ValueError("durée d'observation négative")
        if self.measured is not None and not 0 <= self.measured <= 1:
            raise ValueError("fiabilité hors de [0, 1]")

    @property
    def reliability(self) -> Decimal | None:
        return self.measured if self.observed_trading_days >= MIN_TRADING_DAYS else None
