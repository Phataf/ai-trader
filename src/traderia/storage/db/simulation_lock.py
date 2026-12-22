"""Verrou unique d'une session simulée, valable pour toute la base et entre processus.

C'est un verrou consultatif de session PostgreSQL, sur une connexion réservée : le serveur le rend de lui-même quand
cette connexion meurt. Il se prend sans attendre, avant toute lecture, et se garde jusqu'à la fin de la session.

- La connexion est retirée de sa réserve : rendue au lot, elle garderait le verrou sans propriétaire.
- ``held`` interroge le serveur sur **cette** connexion. Une erreur, un autre processus serveur ou un verrou absent
  valent une perte, et une perte est définitive : une connexion rétablie n'est plus celle qui tenait le verrou."""

from __future__ import annotations

from contextlib import suppress
from typing import Final

from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import SQLAlchemyError

from traderia.observability.logging import get_logger

from .streams import advisory_key

_KEY: Final = advisory_key("simulation", "session")
_TAKE: Final = text("SELECT pg_try_advisory_lock(:key), pg_backend_pid()")
_HELD: Final = text(
    "SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND granted AND objsubid = 1 "
    "AND pid = pg_backend_pid() "
    "AND database = (SELECT oid FROM pg_database WHERE datname = current_database()) "
    "AND ((classid::bigint << 32) | objid::bigint) = :key), pg_backend_pid()"
)
_GIVE_BACK: Final = text("SELECT pg_advisory_unlock(:key), pg_backend_pid()")

_log = get_logger(__name__)


class SimulationLockHeldError(RuntimeError):
    """Une autre session simulée tient cette base."""


class SimulationLock:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._connection: Connection | None = None
        self._pid = 0
        self._lost = False

    def take(self) -> None:
        """``SimulationLockHeldError`` aussitôt si le verrou est tenu ; toute panne de la base remonte."""
        if self._connection is not None or self._lost:
            raise RuntimeError("verrou de simulation déjà pris ou perdu par cet objet")
        connection = self._engine.connect().execution_options(isolation_level="AUTOCOMMIT")
        try:
            connection.detach()
            taken, pid = connection.execute(_TAKE, {"key": _KEY}).one()
            if not taken:
                raise SimulationLockHeldError("une session simulée est déjà en cours sur cette base")
        except BaseException:
            connection.close()
            raise
        self._connection, self._pid = connection, int(pid)

    def held(self) -> bool:
        if self._connection is None or self._lost:
            return False
        try:
            held, pid = self._connection.execute(_HELD, {"key": _KEY}).one()
        except SQLAlchemyError as error:
            _log.critical("simulation_lock.unreadable", error_type=type(error).__name__)
            held, pid = False, 0
        self._lost = not held or int(pid) != self._pid
        return not self._lost

    def release(self) -> None:
        """Rend le verrou et ferme la connexion ; sans effet s'il n'est pas pris."""
        connection, self._connection = self._connection, None
        if connection is None:
            return
        with suppress(SQLAlchemyError):  # la fermeture suffit : le serveur rend le verrou avec la connexion
            connection.execute(_GIVE_BACK, {"key": _KEY})
        connection.close()


__all__ = ["SimulationLock", "SimulationLockHeldError"]
