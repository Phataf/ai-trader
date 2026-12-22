"""Débit des ordres d'une session **simulée** : le budget que lit le Compliance Engine.

Le courtier factice n'a ni terminal ni limiteur partagé. Ce compteur garde les envois de la dernière minute et applique
la part ordinaire de la politique signée (``config/compliance.yaml``). Sorties comprises : il est donc plus sévère que
le vrai partage, jamais plus large. Il ne retient aucune sortie, car seules les entrées lisent ce budget.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta
from typing import Final

from traderia.control.compliance.ports import BudgetAvailability
from traderia.core.contracts.compliance import RateLimitPolicy
from traderia.core.contracts.enums import RequestCategory
from traderia.core.ports import Clock

_WINDOW: Final = timedelta(minutes=1)


class SimulatedPace:
    def __init__(self, *, account_ref: str, policy: RateLimitPolicy, clock: Clock) -> None:
        self._ref = account_ref
        self._share = policy.ordinary_per_minute(RequestCategory.TRADE)
        self._clock = clock
        self._sent: deque[datetime] = deque()

    def sent(self) -> None:
        """À appeler juste avant chaque remise au courtier."""
        now = self._clock.now()
        while self._sent and now - self._sent[0] >= _WINDOW:
            self._sent.popleft()
        self._sent.append(now)

    def availability(self, account_ref: str, category: RequestCategory, at_utc: datetime) -> BudgetAvailability | None:
        """``None`` pour un autre compte ou une autre catégorie : ce compteur n'en sait rien."""
        if account_ref != self._ref or category is not RequestCategory.TRADE:
            return None
        recent = [at for at in self._sent if at_utc - at < _WINDOW]
        excess = len(recent) - self._share
        return BudgetAvailability(
            remaining={f"account:{account_ref}:{category.value}:ordinary": max(-excess, 0)},
            next_free_at=recent[excess] + _WINDOW if excess >= 0 else None,
        )


__all__ = ["SimulatedPace"]
