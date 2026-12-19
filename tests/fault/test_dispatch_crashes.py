"""AC1-12 : au plus un ordre par commande, quel que soit l'instant où le processus meurt (jalon 1.7.1).

Le processus meurt à chaque étape, redémarre, puis reprend comme le fera le service : récupérer d'abord, envoyer
ensuite ce qui est encore ``PENDING``. Courtier factice ; la preuve sur un vrai terminal relève de la démo.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.dispatch_support import (
    ENTRIES,
    REDUCTIONS,
    Answer,
    Command,
    CrashError,
    StopReading,
    World,
    closing,
    entry,
)
from tests.fault.test_kill_switch_without_agent_or_database import A, Desk, command
from tests.guardian_support import write_as_guardian
from tests.modification_support import no_previous_modification
from traderia.core.contracts import LockFile
from traderia.core.contracts.enums import CommandStatus, KillSwitchLevel
from traderia.mt5.dispatch import Dispatcher, adds_risk, check_transition

pytestmark = pytest.mark.fault

S = CommandStatus
NOTHING_HAPPENED = {S.REJECTED, S.CANCELLED, S.EXPIRED, S.FAILED}
NONE, PAUSE, CLOSE = KillSwitchLevel.NONE, KillSwitchLevel.PAUSE_ENTRIES, KillSwitchLevel.CLOSE_ALL_AND_LOCK


def run_once(world: World, crash_at: int | None) -> bool:
    """Une vie du processus ; rend vrai si elle s'est terminée par un arrêt brutal."""
    world.restart(crash_at)
    worker = Dispatcher(
        journal=world,
        verify=world.verify,
        prepare=world.prepare,
        entry_doubts=world.entry_doubts,
        stop_move_unknown=world.stop_move_unknown,
        stop_state=world.stop_state,
        clock=world.clock,
        modifications=no_previous_modification(),
    )
    try:
        if worker.recover(world.command.command_id) is S.PENDING:
            worker.dispatch(world.command)
    except CrashError:
        return True
    return False


def check(world: World) -> None:
    """Vrai à tout instant, arrêt brutal ou non."""
    assert world.sends <= 1
    for before, after in world.moves:
        check_transition(before, after)
    if world.executed:
        assert world.current not in NOTHING_HAPPENED | {S.PENDING}
    readings = [e for e in world.events if e.startswith("stop:")]
    if not adds_risk(world.command):
        assert readings == []
    elif world.sends:
        assert world.events[world.events.index("send") - 1] == "stop:NONE"


@pytest.mark.parametrize("answer", list(Answer))
@pytest.mark.parametrize("make", [*ENTRIES, *REDUCTIONS])
def test_a_crash_at_each_step_never_sends_twice(make: Callable[[], Command], answer: Answer) -> None:
    crash_at = 0
    while True:
        crash_at += 1
        world = World(make(), answer)
        crashed = run_once(world, crash_at)
        check(world)
        assert not run_once(world, None)
        check(world)
        assert world.current not in {S.PENDING, S.SENDING, None}
        if not crashed:
            break
    # au moins : avant et après SENDING, avant et après l'état final
    assert crash_at > 4


@dataclass(frozen=True)
class Scenario:
    make: Callable[[], Command]
    answer: Answer
    stops: tuple[StopReading, ...]
    advances: tuple[int, ...]
    crashes: tuple[int | None, ...]


READINGS: tuple[StopReading, ...] = (NONE, NONE, NONE, PAUSE, CLOSE, None, OSError)
SCENARIOS = st.builds(
    Scenario,
    make=st.sampled_from([*ENTRIES, *REDUCTIONS]),
    answer=st.sampled_from(list(Answer)),
    stops=st.lists(st.sampled_from(READINGS), min_size=1, max_size=6).map(tuple),
    advances=st.lists(st.integers(min_value=0, max_value=15), max_size=12).map(tuple),
    crashes=st.lists(st.one_of(st.none(), st.integers(min_value=1, max_value=16)), max_size=5).map(tuple),
)


@pytest.mark.property
@pytest.mark.slow
@settings(max_examples=10_000, deadline=None)
@given(SCENARIOS)
def test_ten_thousand_histories_never_send_twice(scenario: Scenario) -> None:
    world = World(scenario.make(), scenario.answer, scenario.stops, scenario.advances)
    for crash_at in (*scenario.crashes, None):
        run_once(world, crash_at)
        check(world)
    assert world.current not in {S.PENDING, S.SENDING, None}


# --- avec le vrai arrêt d'urgence et de vrais fichiers ---------------------------------------------------------------


def timed(make: Callable[[], Command], desk: Desk) -> Command:
    now = desk.clock.now()
    data = make().model_dump() | {"created_at": now, "expires_at": now + timedelta(seconds=30)}
    return type(make()).model_validate(data)


def engage_pause(desk: Desk) -> None:
    desk.switch.engage(command(PAUSE))


def guardian_lock_only(desk: Desk) -> None:
    """Le gardien vient de verrouiller ; le journal de Python n'en sait rien."""
    lock = LockFile(login=desk.files.login, level=CLOSE, since_utc=desk.clock.now(), origin="GUARDIAN", reason="marge")
    write_as_guardian(desk.files, lock)


def corrupt_lock(desk: Desk) -> None:
    desk.files.lock_path.write_bytes(b"{")


def folder_gone(desk: Desk) -> None:
    desk.files.directory.rename(desk.files.directory.with_name("elsewhere"))


@pytest.mark.parametrize("strike", [engage_pause, guardian_lock_only, corrupt_lock, folder_gone])
@pytest.mark.parametrize("make", [entry, closing])
def test_the_real_stop_is_seen_even_between_sending_and_the_call(
    tmp_path: Path, make: Callable[[], Command], strike: Callable[[Desk], None]
) -> None:
    desk = Desk(tmp_path)
    world = World(timed(make, desk))
    world.clock = desk.clock
    assert world.command.account_ref == A

    def during(after: CommandStatus) -> None:
        if after is S.SENDING:
            strike(desk)

    world.on_move = during
    worker = Dispatcher(
        journal=world,
        verify=world.verify,
        prepare=world.prepare,
        entry_doubts=world.entry_doubts,
        stop_move_unknown=world.stop_move_unknown,
        stop_state=desk.switch.state,
        clock=desk.clock,
        modifications=no_previous_modification(),
    )
    final = worker.dispatch(world.command)
    if adds_risk(world.command):
        assert final is S.REJECTED and world.sends == 0
    else:
        assert final is S.FILLED and world.sends == 1
