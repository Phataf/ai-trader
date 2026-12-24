"""Une lecture et l'état qui la remplace quand elle échoue, communs à l'API et à l'exploitation."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from traderia.api import read as r
from traderia.api.schemas import Availability
from traderia.observability.logging import get_logger

log = get_logger("traderia.api")


@dataclass(frozen=True, slots=True)
class Read[T]:
    """Résultat d'une lecture : la valeur, ou l'état qui la remplace."""

    value: T | None
    availability: Availability


def attempt[T](section: str, work: Callable[[], T]) -> Read[T]:
    """Exécute une lecture ; journalise un échec par sa classe et son code SQLSTATE seulement."""
    try:
        return Read(work(), Availability.AVAILABLE)
    except r.NotDeployedError as exc:
        log.info("api_read_not_deployed", section=section, sqlstate=exc.sqlstate)
        return Read(None, Availability.NOT_DEPLOYED)
    except r.ReadError as exc:
        log.warning("api_read_unavailable", section=section, error=exc.kind, sqlstate=exc.sqlstate)
        return Read(None, Availability.UNAVAILABLE)


__all__ = ["Read", "attempt"]
