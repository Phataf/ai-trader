"""Database copy of the emergency stop on PostgreSQL (prerequisite of ADR 0052).

What the database must prove, and a double could not:

- a stop is copied once, whatever the number of passes, services and restarts; a state row appears only on a change;
- the copy never writes « no stop » on a doubt, and never replaces a stored stop by another content;
- ``confirmed`` gives a stop only once its identical copy is read back: the foreign key of a ``KILL_SWITCH`` closing is
  then satisfied, and refused before;
- the local state is read under the database lock, so an older view never lands after a newer one;
- ``tia_control`` alone writes the states; a held lock makes the copy fail in bounded time, and the next pass catches
  up.

Throwaway databases (CI). Everything is simulated."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.factories import management
from tests.kill_switch_copy_support import A, B, StopMachine
from tests.pg_support import PgTestDatabase
from traderia.control.kill_switch_copy_pg import COPY_LOCK_KEY, KillSwitchCopy
from traderia.core.contracts import KillSwitchCommand, KillSwitchState, ManagementCommand
from traderia.core.contracts.enums import KillSwitchLevel, ManagementAction, ManagementReason
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db.records import ContractStore

pytestmark = pytest.mark.integration

L = KillSwitchLevel
CLOSE, PAUSE = L.CLOSE_ALL_AND_LOCK, L.PAUSE_ENTRIES


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def machine(tmp_path: Path) -> StopMachine:
    return StopMachine(tmp_path)


def copy_of(db: PgTestDatabase, machine: StopMachine, role: str = "tia_control") -> KillSwitchCopy:
    return KillSwitchCopy(db.as_role(role), machine.switch, (A, B))


def levels(db: PgTestDatabase) -> list[str]:
    with db.engine.connect() as connection:
        return list(connection.execute(text("SELECT level FROM tia.kill_switch_states ORDER BY state_seq")).scalars())


def copied(db: PgTestDatabase) -> int:
    with db.engine.connect() as connection:
        return int(connection.execute(text("SELECT count(*) FROM tia.kill_switch_commands")).scalar_one())


def emergency_close(stop: KillSwitchCommand) -> ManagementCommand:
    return management(
        reason=ManagementReason.KILL_SWITCH,
        management_intent_id=None,
        risk_decision_id=None,
        compliance_decision_id=None,
        kill_switch_command_id=stop.command_id,
        account_ref=A,
        action=ManagementAction.CLOSE,
        new_stop_loss=None,
    )


# --- one row per change -----------------------------------------------------------------------------------------------


def test_the_life_of_a_stop_gives_one_command_and_three_states(db: PgTestDatabase, machine: StopMachine) -> None:
    assert copy_of(db, machine).copy() == ()
    stop = machine.stop(CLOSE)
    for _ in range(3):  # the copy keeps nothing in memory: an answer lost at commit is this same second pass
        assert copy_of(db, machine).copy() == ()
    machine.rearm(stop)
    assert copy_of(db, machine).copy() == ()
    assert levels(db) == ["NONE", "CLOSE_ALL_AND_LOCK", "NONE"]
    assert copied(db) == 1


@pytest.mark.parametrize("stopped", [False, True])
def test_a_restart_adds_no_row(db: PgTestDatabase, machine: StopMachine, stopped: bool) -> None:
    if stopped:
        machine.stop(PAUSE)
    assert copy_of(db, machine).copy() == ()
    before = (levels(db), copied(db))
    machine.clock.advance(3600)
    machine.restart()
    assert copy_of(db, machine).copy() == ()
    assert (levels(db), copied(db)) == before


def test_the_machine_keeps_the_level_of_the_account_still_stopped(db: PgTestDatabase, machine: StopMachine) -> None:
    stop = machine.stop(CLOSE)
    assert copy_of(db, machine).copy() == ()
    machine.rearm(stop, A)
    assert copy_of(db, machine).copy() == ()
    assert levels(db) == ["CLOSE_ALL_AND_LOCK"]
    machine.rearm(stop, B)
    assert copy_of(db, machine).copy() == ()
    assert levels(db) == ["CLOSE_ALL_AND_LOCK", "NONE"]


def test_two_services_copying_at_once_write_one_row(db: PgTestDatabase, machine: StopMachine) -> None:
    machine.stop(CLOSE)
    ready = threading.Barrier(4)
    results: list[tuple[str, ...]] = []

    def run() -> None:
        ready.wait(30)
        results.append(copy_of(db, machine).copy())

    copy_of(db, machine)  # the engine of the role is created once, before the threads
    threads = [threading.Thread(target=run) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert results == [(), (), (), ()]
    assert (levels(db), copied(db)) == (["CLOSE_ALL_AND_LOCK"], 1)


def test_the_time_zone_of_the_server_changes_nothing(db: PgTestDatabase, machine: StopMachine) -> None:
    with db.engine.begin() as connection:  # read by every connection opened from now on
        connection.execute(text(f"ALTER DATABASE \"{db.name}\" SET timezone = 'Asia/Tokyo'"))
    machine.stop(CLOSE)
    for _ in range(2):
        assert copy_of(db, machine).copy() == ()
    assert levels(db) == ["CLOSE_ALL_AND_LOCK"]


# --- doubts and anomalies ---------------------------------------------------------------------------------------------


def test_an_unreadable_journal_is_never_copied_as_no_stop(db: PgTestDatabase, machine: StopMachine) -> None:
    machine.spoil_journal()
    machine.restart()
    assert machine.switch.state(A) is None
    assert copy_of(db, machine).copy() != ()
    assert (levels(db), copied(db)) == ([], 0)


def test_a_stop_already_copied_stays_the_last_state_when_the_journal_breaks(
    db: PgTestDatabase, machine: StopMachine
) -> None:
    machine.stop(CLOSE)
    assert copy_of(db, machine).copy() == ()
    machine.spoil_journal()
    machine.restart()
    copy = copy_of(db, machine)
    assert copy.copy() != ()
    assert levels(db) == ["CLOSE_ALL_AND_LOCK"]
    assert copy.confirmed(A) is None


def test_a_stored_stop_with_another_content_is_an_anomaly_and_nothing_is_written(
    db: PgTestDatabase, machine: StopMachine
) -> None:
    stop = machine.stop(CLOSE)
    ContractStore(db.as_role("tia_control")).put(stop.model_copy(update={"reason": "autre contenu"}))
    copy = copy_of(db, machine)
    failures = copy.copy()
    assert len(failures) == 1 and "contenu" in failures[0]
    assert (levels(db), copied(db)) == ([], 1)
    assert copy.confirmed(A) is None


# --- the confirmed copy, sole source of a KILL_SWITCH closing ---------------------------------------------------------


def test_a_closing_cites_a_stop_only_after_its_copy(db: PgTestDatabase, machine: StopMachine) -> None:
    stop, store = machine.stop(CLOSE), ContractStore(db.as_role("tia_control"))
    copy = copy_of(db, machine)
    assert copy.confirmed(A) is None
    with pytest.raises(DBAPIError):
        store.put(emergency_close(stop))
    assert copy.copy() == ()
    assert copy.confirmed(A) == stop
    assert not store.put(emergency_close(stop)).duplicate


def test_only_an_active_stop_that_closes_everything_is_confirmed(db: PgTestDatabase, machine: StopMachine) -> None:
    copy = copy_of(db, machine)
    machine.stop(PAUSE)
    assert copy.copy() == ()
    assert copy.confirmed(A) is None
    targeted = machine.stop(CLOSE, A)
    assert copy.copy() == ()
    assert (copy.confirmed(A), copy.confirmed(B)) == (targeted, None)
    assert copy.confirmed("sim-s03") is None
    machine.rearm(targeted, A)
    assert copy.confirmed(A) is None  # lifted locally: the row stays in the database and no longer counts


# --- lock, time limits, rights ----------------------------------------------------------------------------------------


def test_the_local_state_is_read_under_the_database_lock(db: PgTestDatabase, machine: StopMachine) -> None:
    free: list[bool] = []

    class Watched:
        def state(self, account_ref: str) -> KillSwitchState | None:
            with db.engine.begin() as other:
                taken = other.execute(text("SELECT pg_try_advisory_xact_lock(:k)"), {"k": COPY_LOCK_KEY})
                free.append(taken.scalar_one())
            return machine.switch.state(account_ref)

        def active_stops(self, account_ref: str) -> tuple[KillSwitchCommand, ...]:
            return machine.switch.active_stops(account_ref)

    assert KillSwitchCopy(db.as_role("tia_control"), Watched(), (A, B)).copy() == ()
    assert free == [False, False]


def test_a_held_lock_fails_in_bounded_time_and_the_next_pass_catches_up(
    db: PgTestDatabase, machine: StopMachine
) -> None:
    machine.stop(CLOSE)
    copy = KillSwitchCopy(db.as_role("tia_control"), machine.switch, (A, B), lock_timeout=timedelta(milliseconds=200))
    with db.engine.begin() as other:
        other.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": COPY_LOCK_KEY})
        begun = time.monotonic()
        assert len(copy.copy()) == 1
        assert time.monotonic() - begun < 5
    assert levels(db) == []
    assert copy.copy() == ()
    assert levels(db) == ["CLOSE_ALL_AND_LOCK"]


@pytest.mark.parametrize("role", ["tia_exec", "tia_strategy", "tia_agent", "tia_lab", "tia_ops", "tia_ui"])
def test_no_other_service_writes_the_copy(db: PgTestDatabase, machine: StopMachine, role: str) -> None:
    machine.stop(CLOSE)
    assert len(copy_of(db, machine, role).copy()) == 1
    assert (levels(db), copied(db)) == ([], 0)  # one transaction: the command does not stay without its state
