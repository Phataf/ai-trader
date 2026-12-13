"""Jour du serveur : ossature. Le découpage des journées est là, aucune des règles (tests d'abord)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Final, Literal

from traderia.core.contracts.base import ContractModel, ShortText, Slug, UtcDatetime, Version
from traderia.core.contracts.lab import ExperimentResult

from .canonical import unsigned_sha256
from .errors import LabRegistryError

DEFAULT_ID: Final = "utc-midnight"
_TICK: Final = timedelta(microseconds=1)


class ServerDayError(LabRegistryError):
    """Jour du serveur incohérent, ou illisible dans une spécification ou un résultat."""


class DayStart(ContractModel):
    since: UtcDatetime
    utc_minute: int


class ServerDay(ContractModel):
    server_day_id: Slug
    version: Version
    price_source: Slug | None = None
    starts: tuple[DayStart, ...]
    basis: Literal["DECLARED_ASSUMPTION", "XM_MEASURED"]
    reference: ShortText

    def sha256(self) -> str:
        return unsigned_sha256(self)

    @property
    def label(self) -> str:
        return (
            DEFAULT_ID if self.server_day_id == DEFAULT_ID else f"{self.server_day_id}@{self.version}:{self.sha256()}"
        )

    def start_of(self, moment: datetime) -> datetime:
        """Début de la journée qui contient ``moment``."""
        for item in reversed(self.starts):
            if moment < item.since:
                continue
            offset = timedelta(minutes=item.utc_minute)
            start = (moment - offset).replace(hour=0, minute=0, second=0, microsecond=0) + offset
            if start >= item.since:
                return start
            moment = item.since - _TICK  # la journée a commencé avant le changement d'heure
        raise ServerDayError(f"jour du serveur {self.server_day_id} inconnu avant {self.starts[0].since.isoformat()}")


UTC_MIDNIGHT: Final = ServerDay(
    server_day_id=DEFAULT_ID,
    version="1.0.0",
    starts=(DayStart(since=datetime(1970, 1, 1, tzinfo=UTC), utc_minute=0),),
    basis="DECLARED_ASSUMPTION",
    reference="journée de 0 h à 24 h UTC",
)


def registered_server_day(cost_assumptions: str) -> str:
    return DEFAULT_ID


def result_server_day(result: ExperimentResult) -> str:
    return DEFAULT_ID
