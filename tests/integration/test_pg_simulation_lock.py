"""Une seule session simulée à la fois sur une base, entre deux vrais processus et sur deux comptes différents."""

from __future__ import annotations

import multiprocessing
import time
from collections.abc import Iterator
from multiprocessing.synchronize import Event
from typing import Any

import pytest
from sqlalchemy import create_engine, text

from tests.pg_support import PgTestDatabase
from traderia.storage.db.simulation_lock import SimulationLock, SimulationLockHeldError

pytestmark = pytest.mark.integration

ROLE = "tia_control"
PATIENCE = 60.0


def _engine(url: Any) -> Any:
    return create_engine(url, hide_parameters=True, connect_args={"options": f"-c role={ROLE}"})


def _hold(url: Any, taken: Event) -> None:
    """Autre processus : prend le verrou, le dit, puis le garde jusqu'à ce qu'on le tue."""
    held = SimulationLock(_engine(url))  # nommé : sans référence, sa connexion pourrait se fermer d'elle-même
    held.take()
    taken.set()
    time.sleep(PATIENCE)
    held.release()


def _race(url: Any, ready: Any, results: Any) -> None:
    mine = SimulationLock(_engine(url))
    ready.wait(PATIENCE)
    try:
        mine.take()
        results.put("passe")
    except SimulationLockHeldError:
        results.put("refusé")
    ready.wait(PATIENCE)  # le verrou se garde jusqu'à ce que l'autre ait répondu


@pytest.fixture
def mine(pg_db: PgTestDatabase) -> Iterator[SimulationLock]:
    lock = SimulationLock(pg_db.as_role(ROLE))
    yield lock
    lock.release()


def test_another_process_holds_the_lock_until_it_dies(pg_db: PgTestDatabase, mine: SimulationLock) -> None:
    """Aucun événement ne sert à le faire partir : ``Event.set`` attend le réveil de qui dort dessus, donc sans fin
    s'il a été tué."""
    context = multiprocessing.get_context("spawn")
    taken = context.Event()
    other = context.Process(target=_hold, args=(pg_db.url(), taken), daemon=True)
    other.start()
    try:
        assert taken.wait(PATIENCE), "l'autre processus n'a pas pris le verrou"
        with pytest.raises(SimulationLockHeldError):
            mine.take()
        other.kill()  # coupure brutale : aucun geste de fin
        other.join(PATIENCE)
        assert other.exitcode is not None, "l'autre processus vit encore"
        with pg_db.engine.connect() as connection:  # le serveur rend le verrou avec la connexion morte
            connection.execute(text("SELECT pg_sleep(1)"))
        mine.take()
        assert mine.held()
    finally:
        other.kill()  # sans effet s'il est déjà mort
        other.join(PATIENCE)


def test_two_processes_that_start_together_leave_one_winner(pg_db: PgTestDatabase) -> None:
    context = multiprocessing.get_context("spawn")
    ready, results = context.Barrier(2), context.Queue()
    both = [context.Process(target=_race, args=(pg_db.url(), ready, results), daemon=True) for _ in range(2)]
    for process in both:
        process.start()
    answers = sorted(results.get(timeout=PATIENCE) for _ in both)
    for process in both:
        process.join(PATIENCE)
    assert answers == ["passe", "refusé"]
    assert [process.exitcode for process in both] == [0, 0]


def test_a_connection_cut_by_the_server_loses_the_lock_for_good(pg_db: PgTestDatabase, mine: SimulationLock) -> None:
    mine.take()
    with pg_db.engine.connect() as connection:
        cut = connection.execute(
            text(
                "SELECT count(pg_terminate_backend(pid)) FROM pg_locks WHERE locktype = 'advisory' AND granted "
                "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
            )
        ).scalar_one()
    assert cut == 1
    assert not mine.held()
    assert not mine.held()
