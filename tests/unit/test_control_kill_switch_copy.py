"""Database copy of the emergency stop (prerequisite of ADR 0052): what it writes, and what it never does.

The rule that decides the state row is pure and tested here. The SQL is proven on PostgreSQL only
(``tests/integration/test_pg_kill_switch_copy.py``)."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError

from tests.kill_switch_copy_support import NOW, A, B, StopMachine
from traderia.control.kill_switch_copy_pg import KillSwitchCopy, state_to_write
from traderia.core.contracts import KillSwitchState
from traderia.core.contracts.enums import KillSwitchLevel

pytestmark = pytest.mark.unit

L = KillSwitchLevel


def state(level: KillSwitchLevel, minutes: int = 0) -> KillSwitchState:
    return KillSwitchState(level=level, since=NOW + timedelta(minutes=minutes))


class DeadEngine:
    """A database that never answers."""

    calls = 0

    def begin(self) -> Any:
        self.calls += 1
        raise OperationalError("SELECT 1", {}, Exception("private text of the server"))


def dead() -> Engine:
    return cast(Engine, DeadEngine())


# --- which state row is written ---------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("read", "last", "written"),
    [
        pytest.param([state(L.NONE)], None, state(L.NONE), id="first row, no stop"),
        pytest.param([state(L.NONE, 5)], state(L.NONE), None, id="still no stop, after a restart"),
        pytest.param([state(L.PAUSE_ENTRIES)], state(L.NONE), state(L.PAUSE_ENTRIES), id="a stop appears"),
        pytest.param([state(L.PAUSE_ENTRIES)], state(L.PAUSE_ENTRIES), None, id="same stop"),
        pytest.param([state(L.PAUSE_ENTRIES, 5)], state(L.PAUSE_ENTRIES), state(L.PAUSE_ENTRIES, 5), id="another stop"),
        pytest.param([state(L.NONE, 9)], state(L.CLOSE_ALL_AND_LOCK), state(L.NONE, 9), id="lifted"),
        pytest.param(
            [state(L.NONE), state(L.CLOSE_ALL_AND_LOCK, 2)], None, state(L.CLOSE_ALL_AND_LOCK, 2), id="strongest"
        ),
        pytest.param(
            [state(L.PAUSE_ENTRIES, 3), state(L.PAUSE_ENTRIES, 1)], None, state(L.PAUSE_ENTRIES, 1), id="oldest of two"
        ),
    ],
)
def test_a_complete_reading_writes_the_strongest_state_only_when_it_changed(
    read: list[KillSwitchState], last: KillSwitchState | None, written: KillSwitchState | None
) -> None:
    assert state_to_write(read, last) == written


@pytest.mark.parametrize(
    ("read", "last", "written"),
    [
        pytest.param([None], None, None, id="nothing known"),
        pytest.param([None], state(L.CLOSE_ALL_AND_LOCK), None, id="a doubt never lifts a stop"),
        pytest.param([None, state(L.NONE)], None, None, id="no stop is never written on a doubt"),
        pytest.param([None, state(L.PAUSE_ENTRIES)], state(L.CLOSE_ALL_AND_LOCK), None, id="never lowered"),
        pytest.param([None, state(L.PAUSE_ENTRIES, 5)], state(L.PAUSE_ENTRIES), None, id="same level"),
        pytest.param(
            [None, state(L.CLOSE_ALL_AND_LOCK)],
            state(L.PAUSE_ENTRIES),
            state(L.CLOSE_ALL_AND_LOCK),
            id="a known stop still raises the level",
        ),
        pytest.param([None, state(L.PAUSE_ENTRIES)], None, state(L.PAUSE_ENTRIES), id="known stop, empty table"),
    ],
)
def test_an_incomplete_reading_only_ever_raises_the_level(
    read: list[KillSwitchState | None], last: KillSwitchState | None, written: KillSwitchState | None
) -> None:
    assert state_to_write(read, last) == written


# --- a dead database changes nothing to the stop ----------------------------------------------------------------------


def test_a_dead_database_is_reported_without_its_text_and_leaves_the_stop_in_place(tmp_path: Path) -> None:
    machine = StopMachine(tmp_path)
    command = machine.stop(L.CLOSE_ALL_AND_LOCK)
    failures = KillSwitchCopy(dead(), machine.switch, (A, B)).copy()
    assert len(failures) == 1
    assert "private text" not in failures[0]
    for account in (A, B):
        seen = machine.switch.state(account)
        assert seen is not None and seen.level is L.CLOSE_ALL_AND_LOCK
        assert machine.switch.active_stops(account) == (command,)


def test_no_copy_is_confirmed_while_the_database_is_dead(tmp_path: Path) -> None:
    machine = StopMachine(tmp_path)
    machine.stop(L.CLOSE_ALL_AND_LOCK)
    assert KillSwitchCopy(dead(), machine.switch, (A, B)).confirmed(A) is None


def test_stopping_and_rearming_never_call_the_copy(tmp_path: Path) -> None:
    machine = StopMachine(tmp_path)
    engine = DeadEngine()
    KillSwitchCopy(cast(Engine, engine), machine.switch, (A, B))
    machine.rearm(machine.stop(L.PAUSE_ENTRIES))
    assert machine.switch.sync() == ()
    assert engine.calls == 0


def test_a_copy_without_any_account_is_refused(tmp_path: Path) -> None:
    machine = StopMachine(tmp_path)
    with pytest.raises(ValueError, match="compte"):
        KillSwitchCopy(dead(), machine.switch, ())
