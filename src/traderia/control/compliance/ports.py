"""Port de LECTURE du budget partagé de requêtes (migration 0007), pour le Compliance Engine.

Aucune réservation ici : la réservation atomique reste au connecteur, juste avant chaque appel. Le contrôle lit
seulement la capacité restante pour différer une intention qui dépasserait les plafonds. L'adaptateur PostgreSQL
viendra quand le côté connecteur sera câblé ; aucune migration n'est nécessaire.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol, runtime_checkable

from traderia.core.contracts import RequestCategory


@dataclass(frozen=True, slots=True)
class BudgetAvailability:
    remaining: Mapping[str, int]  # capacité restante par clé partagée, dans la minute glissante
    next_free_at: datetime | None  # instant où une clé épuisée retrouve une place, s'il est connu


@runtime_checkable
class BudgetAvailabilityPort(Protocol):
    def availability(self, account_ref: str, category: RequestCategory, at_utc: datetime) -> BudgetAvailability | None:
        """Capacité restante des clés qui visent ce compte (système, VPS, terminal, compte) ; ``None`` si le budget est
        illisible. Lecture seule : n'écrit rien et ne réserve rien."""
        ...
