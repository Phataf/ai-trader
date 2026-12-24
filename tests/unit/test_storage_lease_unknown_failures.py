"""Échecs inconnus hors pilote (plan v2 du bail) : l'attente d'une connexion du pool (``sqlalchemy.exc.TimeoutError``)
n'est pas une ``DBAPIError``. Elle aussi efface la preuve, et l'appelant reçoit une ``LeaseError``."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from tests.mt5_support import FakeTime
from traderia.storage.db.budget import ConnectorLease, LeaseError

pytestmark = pytest.mark.unit


class Result:
    def scalar_one(self) -> int:
        return 7


class PoolEngine:
    def __init__(self, time: FakeTime) -> None:
        self.time = time
        self.exhausted = False

    @contextmanager
    def begin(self) -> Iterator[PoolEngine]:
        if self.exhausted:
            self.time.sleep(30)
            raise PoolTimeoutError("QueuePool limit reached")
        yield self

    def execute(self, statement: Any, params: Any = None) -> Result:
        if str(statement).startswith("SET LOCAL"):  # réglage de la transaction : ni appel du bail, ni attente
            return Result()
        self.time.sleep(1)
        return Result()


def lease() -> tuple[ConnectorLease, PoolEngine, FakeTime]:
    time = FakeTime()
    engine = PoolEngine(time)
    held = ConnectorLease(
        engine=cast(Engine, engine),
        terminal_ref="terminal-a",
        account_ref="xm-demo-a",
        process_id=uuid4(),
        monotonic=time.monotonic,
    )
    return held, engine, time


def test_a_pool_timeout_on_a_heartbeat_erases_the_proof() -> None:
    held, engine, _ = lease()
    held.acquire()
    engine.exhausted = True
    with pytest.raises(LeaseError):
        held.heartbeat()
    assert held.proven_at() is None
    engine.exhausted = False
    held.heartbeat()
    assert held.proven_at() is not None


def test_a_pool_timeout_on_a_take_erases_the_proof() -> None:
    held, engine, _ = lease()
    held.acquire()
    engine.exhausted = True
    with pytest.raises(LeaseError):
        held.acquire()
    assert held.proven_at() is None
