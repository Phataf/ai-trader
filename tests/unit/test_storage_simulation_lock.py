"""Verrou unique d'une session simulée, sans PostgreSQL : ce que le verrou répond quand sa connexion change ou meurt.

La preuve entre deux processus est dans ``tests/integration/test_pg_simulation_lock.py``.
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

from traderia.storage.db.simulation_lock import SimulationLock, SimulationLockHeldError

pytestmark = pytest.mark.unit


class Server:
    """Une connexion : le numéro de son processus serveur et ce que le serveur sait du verrou."""

    def __init__(self, *, free: bool = True) -> None:
        self.free = free
        self.pid = 41
        self.broken = False
        self.connections = 0
        self.closed = 0
        self.detached = False

    # moteur
    def connect(self) -> Server:
        self.connections += 1
        return self

    # connexion
    def execution_options(self, **options: Any) -> Server:
        assert options == {"isolation_level": "AUTOCOMMIT"}  # aucune transaction ouverte pendant toute la session
        return self

    def detach(self) -> None:
        self.detached = True

    def execute(self, statement: Any, parameters: Any = None) -> Server:
        if self.broken:
            raise OperationalError("SELECT", {}, OSError("connexion perdue"))
        self.asked = str(statement)
        return self

    def one(self) -> tuple[bool, int]:
        return (self.free, self.pid)

    def close(self) -> None:
        self.closed += 1


def lock(server: Server) -> SimulationLock:
    return SimulationLock(cast(Engine, server))


def test_a_lock_already_held_refuses_without_waiting_and_closes_its_connection() -> None:
    server = Server(free=False)
    with pytest.raises(SimulationLockHeldError):
        lock(server).take()
    assert "pg_try_advisory_lock" in server.asked
    assert server.closed == 1


def test_the_lock_is_held_until_it_is_given_back() -> None:
    server = Server()
    held = lock(server)
    assert not held.held()
    held.take()
    assert held.held() and held.held()
    held.release()
    assert not held.held()
    assert (server.connections, server.closed) == (1, 1)


def test_the_connection_never_goes_back_to_the_pool_with_the_lock() -> None:
    """Rendue au lot, elle garderait le verrou sans que personne ne le sache."""
    server = Server()
    lock(server).take()
    assert server.detached


def test_a_second_take_is_refused() -> None:
    held = lock(Server())
    held.take()
    with pytest.raises(RuntimeError):
        held.take()


def test_a_broken_connection_loses_the_lock_for_good() -> None:
    server = Server()
    held = lock(server)
    held.take()
    server.broken = True
    assert not held.held()
    server.broken = False
    assert not held.held()  # une connexion revenue n'est plus celle qui tenait le verrou


def test_a_silent_reconnection_is_a_lost_lock() -> None:
    server = Server()
    held = lock(server)
    held.take()
    server.pid = 42
    assert not held.held()
    server.pid = 41
    assert not held.held()


def test_a_lock_gone_from_the_server_is_lost() -> None:
    server = Server()
    held = lock(server)
    held.take()
    server.free = False
    assert not held.held()
