"""Market Intelligence Engine (jalon 3.3) : faits datés, sources, lacunes. Ne décide rien."""

from .engine import IntelligencePorts, MarketIntelligenceEngine, replay_digest
from .identity import FactIdentityError, check_identities, make_conflict, make_fact
from .ports import (
    BarRequest,
    CalendarCoverage,
    CalendarRead,
    IntelligenceReadError,
    ObservationRead,
    SeriesRequest,
    SnapshotRequest,
)

__all__ = [
    "BarRequest",
    "CalendarCoverage",
    "CalendarRead",
    "FactIdentityError",
    "IntelligencePorts",
    "IntelligenceReadError",
    "MarketIntelligenceEngine",
    "ObservationRead",
    "SeriesRequest",
    "SnapshotRequest",
    "check_identities",
    "make_conflict",
    "make_fact",
    "replay_digest",
]
