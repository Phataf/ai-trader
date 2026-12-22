"""Battement d'un service dans ``tia.service_states`` : une ligne par rôle, écrite par ce rôle seul.

La base impose que ``service`` soit le rôle connecté, et l'heure est la sienne : un service ne peut ni signer pour un
autre, ni dater son battement. Le texte libre ``detail`` n'est jamais écrit. L'API en tire l'état affiché
(``traderia.api.ops.health``) ; un battement qui manque s'y voit par son âge.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Final

from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

from traderia.observability.logging import get_logger

_log = get_logger(__name__)

_BEAT: Final = text(
    "INSERT INTO tia.service_states (service, status, heartbeat_at) "
    "VALUES (current_user, :status, clock_timestamp()) ON CONFLICT (service) DO UPDATE "
    "SET status = excluded.status, heartbeat_at = excluded.heartbeat_at, version = tia.service_states.version + 1"
)


class BeatStatus(StrEnum):
    RUNNING = "running"
    DEGRADED = "degraded"
    STOPPED = "stopped"


class ServiceHeartbeat:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def beat(self, status: BeatStatus) -> bool:
        """``False``, avec un avertissement, si la base ne l'a pas écrit."""
        try:
            with self._engine.begin() as connection:
                connection.execute(_BEAT, {"status": status.value})
        except SQLAlchemyError as error:
            _log.warning("service_heartbeat.not_written", status=status.value, error_type=type(error).__name__)
            return False
        return True


__all__ = ["BeatStatus", "ServiceHeartbeat"]
