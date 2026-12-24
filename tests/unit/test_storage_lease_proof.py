"""Preuve locale du bail du terminal (risque A, lot A3), sans base : moteur factice.

``ConnectorLease`` retient l'instant monotone pris **avant** chaque prise ou battement réussis : il précède donc le
``heartbeat_at`` écrit par la base. Trois sortes d'échec :

- **perte prouvée** (``lock_not_available`` sur le battement ou la prise, pour un processus qui tenait le bail : une
  autre génération le tient) : la preuve est effacée et le processus est exclu ; il ne fait plus aucun appel ;
- **refus de réservation** (``lock_not_available`` : battement périmé, ou bail repris) : la preuve est seulement
  effacée ; un battement périmé seul ne fait pas refuser le battement, qui la rend s'il réussit ;
- **échec inconnu** (base injoignable, délai) : la preuve est effacée aussitôt, plus aucun envoi. Elle revient au
  prochain battement réussi, qui prouve que la génération est toujours la nôtre (la fonction SQL la contrôle).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, cast
from uuid import uuid4

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import DBAPIError

from tests.factories import NOW
from tests.mt5_support import FakeTime
from traderia.mt5.lease_window import lease_fresh
from traderia.storage.db.budget import ConnectorLease, LeaseError, PgSharedBudget, SharedBudgetUnavailableError

pytestmark = pytest.mark.unit

LOST = "55P03"  # lock_not_available, levé par tia.acquire/heartbeat_connector_lease


class OrigError(Exception):
    def __init__(self, sqlstate: str | None) -> None:
        super().__init__("refus")
        self.sqlstate = sqlstate


class Result:
    def __init__(self, value: int) -> None:
        self.value = value

    def scalar_one(self) -> int:
        return self.value


class FakeEngine:
    """Chaque appel SQL prend 3 s : la preuve doit dater d'avant l'appel."""

    def __init__(self, time: FakeTime) -> None:
        self.time = time
        self.fail: str | bool | None = False  # False : succès ; sinon le SQLSTATE de l'échec (None : inconnu)
        self.generation = 7

    @contextmanager
    def begin(self) -> Iterator[FakeEngine]:
        yield self

    def execute(self, statement: Any, params: Any = None) -> Result:
        if str(statement).startswith("SET LOCAL"):  # réglage de la transaction : ni appel du bail, ni attente
            return Result(0)
        self.time.sleep(3)
        if self.fail is not False:
            sqlstate = self.fail if isinstance(self.fail, str) else None
            raise DBAPIError("SELECT", params, OrigError(sqlstate))
        return Result(self.generation)


def lease() -> tuple[ConnectorLease, FakeEngine, FakeTime]:
    time = FakeTime()
    engine = FakeEngine(time)
    held = ConnectorLease(
        engine=cast(Engine, engine),
        terminal_ref="terminal-a",
        account_ref="xm-demo-a",
        process_id=uuid4(),
        monotonic=time.monotonic,
    )
    return held, engine, time


def test_no_proof_before_the_lease_is_taken() -> None:
    held, _, _ = lease()
    assert held.proven_at() is None


def test_taking_and_beating_prove_from_before_the_database_call() -> None:
    held, _, time = lease()
    start = time.monotonic()
    held.acquire()
    assert held.proven_at() == start  # pas start + 3
    time.sleep(10)
    beat = time.monotonic()
    held.heartbeat()
    assert held.proven_at() == beat


def test_a_refused_heartbeat_erases_the_proof_and_excludes_the_process() -> None:
    held, engine, _ = lease()
    held.acquire()
    engine.fail = LOST
    with pytest.raises(LeaseError):
        held.heartbeat()
    assert held.proven_at() is None
    assert held.excluded()
    engine.fail = False
    with pytest.raises(LeaseError, match="processus exclu"):
        held.heartbeat()  # ni battement
    with pytest.raises(LeaseError, match="processus exclu"):
        held.acquire()  # ni prise : seul un nouveau processus reprend le bail
    assert held.proven_at() is None


@pytest.mark.parametrize("sqlstate", [None, "08006"])  # base injoignable sans SQLSTATE ; connexion perdue
def test_an_unknown_failure_erases_the_proof_and_a_successful_beat_brings_it_back(sqlstate: str | None) -> None:
    held, engine, time = lease()
    held.acquire()
    time.sleep(12)
    engine.fail = sqlstate
    with pytest.raises(LeaseError):
        held.heartbeat()
    assert held.proven_at() is None
    engine.fail = False
    beat = time.monotonic()
    held.heartbeat()
    assert held.proven_at() == beat


def test_an_unknown_failure_closes_the_window_at_once() -> None:
    held, engine, time = lease()
    start = time.monotonic()
    held.acquire()
    time.sleep(12)
    engine.fail = None
    with pytest.raises(LeaseError):
        held.heartbeat()  # à start + 15
    assert lease_fresh(held, start + 15.001) is False


def test_a_refused_or_unknown_take_erases_the_proof() -> None:
    held, engine, _ = lease()
    held.acquire()
    engine.fail = None
    with pytest.raises(LeaseError):
        held.acquire()
    assert held.proven_at() is None
    engine.fail = False
    held.heartbeat()
    assert held.proven_at() is not None  # inconnu : un battement réussi la rend
    engine.fail = LOST  # tenu par un autre processus
    with pytest.raises(LeaseError):
        held.acquire()
    assert held.proven_at() is None
    assert held.excluded()  # perte prouvée : plus aucun appel
    engine.fail = False
    with pytest.raises(LeaseError, match="processus exclu"):
        held.heartbeat()
    assert held.proven_at() is None


def test_releasing_erases_the_proof_before_the_database_call() -> None:
    held, engine, _ = lease()
    held.acquire()
    engine.fail = None
    with pytest.raises(DBAPIError):
        held.release()
    assert held.proven_at() is None


def test_a_refused_reservation_erases_the_proof_without_excluding() -> None:
    """La migration 0007 refuse une réservation en ``lock_not_available`` si le bail n'est plus tenu ou si son
    battement est périmé. Un battement périmé seul ne fait pas refuser le battement : ce refus efface la preuve sans
    exclure, et le prochain battement réussi la rend (la fonction SQL prouve notre génération)."""
    held, engine, time = lease()
    held.acquire()
    budget = PgSharedBudget(lease=held, vps_ref="vps-a")
    engine.fail = None
    with pytest.raises(SharedBudgetUnavailableError):
        budget.reserve({"trade": 1}, NOW)
    assert held.proven_at() is None  # échec inconnu : effacée aussi
    engine.fail = LOST
    with pytest.raises(SharedBudgetUnavailableError):
        budget.reserve({"trade": 1}, NOW)
    assert held.proven_at() is None
    assert not held.excluded()
    engine.fail = False
    beat = time.monotonic()
    held.heartbeat()
    assert held.proven_at() == beat
