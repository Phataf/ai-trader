"""Copie de l'arrêt d'urgence : un programme figé ne retient la fermeture de personne (ADR 0052 et ADR 0056).

La fermeture ``KILL_SWITCH`` d'un autre programme n'exige que ``confirmed`` : la commande copiée, relue identique."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, event, text
from sqlalchemy.exc import OperationalError

from tests.kill_switch_copy_support import A, B, StopMachine
from tests.pg_support import PgTestDatabase
from traderia.control.kill_switch_copy_pg import KillSwitchCopy
from traderia.core.contracts import KillSwitchCommand, KillSwitchState
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db.records import ContractStore

pytestmark = pytest.mark.integration

CLOSE = KillSwitchLevel.CLOSE_ALL_AND_LOCK
BRIEF = timedelta(milliseconds=200)
WRITES = "INSERT INTO tia.kill_switch_commands"


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def machine(tmp_path: Path) -> StopMachine:
    return StopMachine(tmp_path)


class Frozen:
    """L'arrêt local d'un programme qui se fige une fois, pendant qu'il tient le verrou de la copie."""

    def __init__(self, machine: StopMachine, act: Callable[[], None]) -> None:
        self._machine = machine
        self._act: Callable[[], None] | None = act

    def state(self, account_ref: str) -> KillSwitchState | None:
        act, self._act = self._act, None
        if act is not None:
            act()
        return self._machine.switch.state(account_ref)

    def active_stops(self, account_ref: str) -> tuple[KillSwitchCommand, ...]:
        return self._machine.switch.active_stops(account_ref)


@contextmanager
def at(engine: Engine, moment: str, act: Callable[[], None]) -> Iterator[None]:
    """``act`` a lieu juste avant ou juste après l'écriture d'une commande, une seule fois."""
    done: list[None] = []

    def seen(connection: Any, cursor: Any, statement: str, *rest: Any) -> None:
        if WRITES in statement and not done:
            done.append(None)
            act()

    event.listen(engine, moment, seen)
    try:
        yield
    finally:
        event.remove(engine, moment, seen)


def other(db: PgTestDatabase, machine: StopMachine) -> KillSwitchCopy:
    """Le second programme : sa propre connexion, et une attente presque nulle."""
    return KillSwitchCopy(db.engine, machine.switch, (A, B), lock_timeout=BRIEF)


def rows(db: PgTestDatabase) -> tuple[int, list[str]]:
    with db.engine.connect() as connection:
        copied = connection.execute(text("SELECT count(*) FROM tia.kill_switch_commands")).scalar_one()
        levels = connection.execute(text("SELECT level FROM tia.kill_switch_states ORDER BY state_seq")).scalars()
        return int(copied), list(levels)


def test_a_program_frozen_right_after_its_copy_holds_no_other_close(db: PgTestDatabase, machine: StopMachine) -> None:
    stop, engine = machine.stop(CLOSE), db.as_role("tia_control")
    second = other(db, machine)
    seen: list[object] = []
    with at(engine, "after_cursor_execute", lambda: seen.extend((second.copy(), second.confirmed(A)))):
        assert KillSwitchCopy(engine, machine.switch, (A, B)).copy() == ()
    assert seen == [(), stop]
    assert rows(db) == (1, ["CLOSE_ALL_AND_LOCK"])


def test_a_program_frozen_under_the_lock_delays_the_display_only(db: PgTestDatabase, machine: StopMachine) -> None:
    machine.stop(KillSwitchLevel.PAUSE_ENTRIES)
    second = other(db, machine)
    seen: list[object] = []

    def freeze() -> None:
        closing = machine.stop(CLOSE, A)  # posé depuis : le programme figé ne l'a pas copié
        seen.extend((len(second.copy()), second.confirmed(A) == closing))

    assert KillSwitchCopy(db.as_role("tia_control"), Frozen(machine, freeze), (A, B)).copy() == ()
    assert seen == [1, True]
    assert rows(db) == (2, ["CLOSE_ALL_AND_LOCK"])


def test_the_base_takes_the_lock_back_from_a_frozen_program(db: PgTestDatabase, machine: StopMachine) -> None:
    machine.stop(CLOSE)
    second = other(db, machine)
    seen: list[tuple[str, ...]] = []

    def freeze() -> None:
        deadline = time.monotonic() + 30
        while (answer := second.copy()) and time.monotonic() < deadline:
            time.sleep(0.05)
        seen.append(answer)

    frozen = KillSwitchCopy(
        db.as_role("tia_control"), Frozen(machine, freeze), (A, B), idle_timeout=timedelta(milliseconds=300)
    )
    assert len(frozen.copy()) == 1  # sa connexion a été coupée ; rien de ce qu'il allait écrire ne reste
    assert seen == [()] and rows(db) == (1, ["CLOSE_ALL_AND_LOCK"])
    assert frozen.copy() == ()  # une liaison neuve, au passage suivant


def test_another_content_written_meanwhile_is_an_anomaly(db: PgTestDatabase, machine: StopMachine) -> None:
    stop, engine = machine.stop(CLOSE), db.as_role("tia_control")
    copy = KillSwitchCopy(engine, machine.switch, (A, B))

    def meanwhile() -> None:
        ContractStore(db.engine).put(stop.model_copy(update={"reason": "autre contenu"}))

    with at(engine, "before_cursor_execute", meanwhile):
        [failure] = copy.copy()
    assert "contenu" in failure and rows(db) == (1, [])
    assert copy.confirmed(A) is None


def test_a_pause_with_another_content_never_holds_a_close(db: PgTestDatabase, machine: StopMachine) -> None:
    pause = machine.stop(KillSwitchLevel.PAUSE_ENTRIES)
    engine = db.as_role("tia_control")
    ContractStore(engine).put(pause.model_copy(update={"reason": "autre contenu"}))
    closing, copy = machine.stop(CLOSE), KillSwitchCopy(engine, machine.switch, (A, B))
    [failure] = copy.copy()
    assert "contenu" in failure and copy.confirmed(A) == closing
    assert rows(db) == (2, [])


def test_an_answer_lost_after_the_copy_is_caught_up_by_the_next_pass(db: PgTestDatabase, machine: StopMachine) -> None:
    stop, engine = machine.stop(CLOSE), db.as_role("tia_control")
    copy = KillSwitchCopy(engine, machine.switch, (A, B))

    def lose() -> None:
        raise OperationalError("SELECT 1", {}, Exception("réponse perdue"))

    with at(engine, "after_cursor_execute", lose):
        assert len(copy.copy()) == 1
    assert rows(db) == (1, []) and copy.confirmed(A) == stop
    assert copy.copy() == () and rows(db) == (1, ["CLOSE_ALL_AND_LOCK"])
