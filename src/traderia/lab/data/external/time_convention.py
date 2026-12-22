"""Convention horaire d'une source externe, déclarée et jamais déduite des données.

- ``UTC`` : horodatages déjà en UTC ;
- ``FIXED_OFFSET`` : décalage fixe, sans changement d'heure (par exemple l'heure normale de l'Est toute l'année,
  UTC-5) ;
- ``SERVER_NY_OFFSET`` : heure d'un serveur MT5 calée sur New York plus un décalage, déléguée à ``TimeBasis`` pour un
  résultat identique à l'import MT5 existant.

Le contrôle ``TIMEZONE`` de ``check_bars`` signale une convention mal déclarée (ouvertures hebdomadaires décalées).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from ..mt5_csv import TimeBasis

ConventionKind = Literal["UTC", "FIXED_OFFSET", "SERVER_NY_OFFSET"]


@dataclass(frozen=True, slots=True)
class TimeConvention:
    kind: ConventionKind
    offset_hours: int = 0

    def __post_init__(self) -> None:
        if self.kind not in ("UTC", "FIXED_OFFSET", "SERVER_NY_OFFSET"):
            raise ValueError(f"convention horaire inconnue : {self.kind!r}")
        if self.kind == "UTC" and self.offset_hours:
            raise ValueError("aucun décalage pour une source en UTC")
        if self.kind == "FIXED_OFFSET" and not self.offset_hours:
            raise ValueError("décalage fixe nul : déclarer UTC")
        if not -12 <= self.offset_hours <= 14:
            raise ValueError("décalage hors plage")

    def _basis(self) -> TimeBasis | None:
        if self.kind == "UTC":
            return TimeBasis("UTC")
        if self.kind == "SERVER_NY_OFFSET":
            return TimeBasis("SERVER_NY_OFFSET", self.offset_hours)
        return None

    def describe(self) -> str:
        basis = self._basis()
        if basis is not None:
            return basis.describe()
        return f"heure fixe UTC{self.offset_hours:+d}, sans changement d'heure, convertie en UTC"

    def to_utc(self, naive: datetime) -> datetime | None:
        """Convertit ; ``None`` si l'heure n'existe pas dans la convention (saut de printemps de New York)."""
        basis = self._basis()
        if basis is not None:
            return basis.to_utc(naive)
        return (naive - timedelta(hours=self.offset_hours)).replace(tzinfo=UTC)
