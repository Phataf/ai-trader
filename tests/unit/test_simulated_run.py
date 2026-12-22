"""Une session **simulée** qui tourne : l'arrêt demandé, sa fin, et la perte du verrou.

L'arrêt demandé n'est pas l'arrêt d'urgence. Dès la demande, plus aucune entrée ; chaque position est inscrite au carnet
des sorties et suit le chemin de toutes les autres ; la boucle continue de tourner, au plus la durée réglée. S'il reste
une position, un ordre ou une commande sans issue, la fin n'est pas constatée. Rien n'est renvoyé, rien n'est fermé hors
du contrôle.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW
from traderia.control.risk import rules
from traderia.control_service.loop import PassHealth, PassReport
from traderia.control_service.simulated_run import Phase, Remaining, SimulatedSession
from traderia.control_service.simulated_session import EndKind, SessionEnd
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit

ACCOUNT = "sim-s01"
WAIT = timedelta(seconds=300)
EMPTY = Remaining(ledger_seq=12, open_positions=0, resting_orders=0, unsettled_commands=0)


class World:
    """Boucle et port en mémoire ; chaque geste est noté dans l'ordre."""

    def __init__(self) -> None:
        self.clock = FixedClock(NOW)
        self.done: list[str] = []
        self.locked = True
        self.health = PassHealth.HEALTHY
        self.left = replace(EMPTY, open_positions=2)
        self.limits: tuple[str, ...] | None = ()
        self.ends: list[SessionEnd] = []
        self.failing: dict[str, Exception] = {}
        self.session = SimulatedSession(self, self, account_ref=ACCOUNT, stop_wait=WAIT, clock=self.clock)

    def _do(self, what: str) -> None:
        self.done.append(what)
        if what in self.failing:
            raise self.failing[what]

    # --- boucle

    def request_stop(self) -> None:
        self._do("no more entries")

    def run_once(self) -> PassReport:
        self._do("pass")
        return PassReport(health=self.health, failed=(), held_exits=(), still_due=(), intents=0, integrity_seconds=None)

    # --- port

    def holds_lock(self) -> bool:
        return self.locked

    def close_everything(self) -> tuple[int, ...]:
        self._do("close everything")
        return (7, 8)

    def record_stop_requested(self, positions: tuple[int, ...]) -> None:
        assert positions == (7, 8)
        self._do("stop recorded")

    def remaining(self) -> Remaining:
        self._do("read what is left")
        return self.left

    def register_limits(self) -> tuple[str, ...] | None:
        return self.limits

    def limits_touched(self) -> tuple[str, ...]:
        return ()

    def record_end(self, finished: SessionEnd) -> None:
        self.ends.append(finished)
        self._do("end recorded")

    # --- essais

    def stopping(self) -> World:
        self.session.request_stop()
        self.session.step()
        self.done.clear()
        return self


@pytest.fixture
def world() -> World:
    return World()


# --- avant toute demande ----------------------------------------------------------------------------------------------


def test_a_session_runs_until_someone_asks_it_to_stop(world: World) -> None:
    for _ in range(3):
        assert world.session.step().phase is Phase.RUNNING
        world.clock.advance(86_400)  # aucune échéance n'arrête une session
    assert world.done == ["pass"] * 3
    assert world.ends == []


@pytest.mark.parametrize("seconds", [0, 29, 3601, -1])
def test_a_wait_outside_its_bounds_is_refused(world: World, seconds: int) -> None:
    with pytest.raises(ValueError, match="30"):
        SimulatedSession(world, world, account_ref=ACCOUNT, stop_wait=timedelta(seconds=seconds), clock=world.clock)


@pytest.mark.parametrize("seconds", [30, 3600])
def test_both_bounds_are_accepted(world: World, seconds: int) -> None:
    SimulatedSession(world, world, account_ref=ACCOUNT, stop_wait=timedelta(seconds=seconds), clock=world.clock)


# --- arrêt demandé ----------------------------------------------------------------------------------------------------


def test_the_stop_closes_the_entries_before_the_next_pass(world: World) -> None:
    world.session.request_stop()
    assert world.done == []  # la demande vient d'un autre fil : elle ne fait rien elle-même
    state = world.session.step()
    assert world.done == ["no more entries", "close everything", "stop recorded", "pass", "read what is left"]
    assert (state.phase, state.stop_requested_at, state.deadline_at) == (Phase.STOPPING, NOW, NOW + WAIT)
    assert (state.closing, state.left, state.end) == ((7, 8), world.left, None)


def test_a_repeated_request_changes_nothing(world: World) -> None:
    world.stopping()
    world.clock.advance(100)
    world.session.request_stop()
    state = world.session.step()
    assert world.done == ["pass", "read what is left"]
    assert state.deadline_at == NOW + WAIT  # l'attente ne s'allonge jamais


def test_the_session_ends_ordinarily_when_nothing_is_left(world: World) -> None:
    world.stopping()
    world.clock.advance(60)
    world.left = EMPTY
    state = world.session.step()
    [finished] = world.ends
    assert (state.phase, state.end) == (Phase.ENDED, finished)
    assert (finished.kind, finished.at, finished.ledger_seq) == (EndKind.ORDINARY, NOW + timedelta(seconds=60), 12)
    assert finished.limits == ()


def test_the_end_names_the_rule_that_was_reached(world: World) -> None:
    world.stopping()
    world.left, world.limits = EMPTY, (rules.RULE_LOSS_PAUSE,)
    world.session.step()
    assert [(item.kind, item.limits) for item in world.ends] == [(EndKind.ON_LIMIT, (rules.RULE_LOSS_PAUSE,))]


@pytest.mark.parametrize(
    "left",
    [
        {"open_positions": 1},
        {"resting_orders": 1},
        {"unsettled_commands": 1},
        {"open_positions": None},
        {"resting_orders": None},
        {"unsettled_commands": None},
        {"ledger_seq": None},
    ],
)
def test_whatever_is_left_waits_then_the_end_is_not_constated(world: World, left: dict[str, Any]) -> None:
    world.stopping()
    world.left = replace(EMPTY, **left)
    world.clock.advance(299)
    assert world.session.step().phase is Phase.STOPPING
    assert world.ends == []
    world.clock.advance(1)
    assert world.session.step().phase is Phase.ENDED
    [finished] = world.ends
    assert finished.kind is EndKind.NOT_CONSTATED
    assert {name: getattr(finished, name) for name in left} == left


def test_a_register_whose_limits_cannot_be_read_is_never_an_ordinary_end(world: World) -> None:
    world.stopping()
    world.left, world.limits = EMPTY, None
    assert world.session.step().phase is Phase.STOPPING
    world.clock.advance(300)
    world.session.step()
    assert [item.kind for item in world.ends] == [EndKind.NOT_CONSTATED]


def test_everything_closed_on_the_very_last_pass_still_ends_ordinarily(world: World) -> None:
    world.stopping()
    world.clock.advance(300)
    world.left = EMPTY
    world.session.step()
    assert [item.kind for item in world.ends] == [EndKind.ORDINARY]


def test_nothing_runs_after_the_end(world: World) -> None:
    world.stopping()
    world.left = EMPTY
    last = world.session.step()
    world.done.clear()
    assert world.session.step() == last
    assert world.done == []
    assert len(world.ends) == 1


def test_a_stop_that_cannot_be_recorded_still_closes_the_entries(world: World) -> None:
    world.failing["stop recorded"] = OSError("panne")
    world.session.request_stop()
    with capture_logs() as logs:
        assert world.session.step().phase is Phase.STOPPING
    assert world.done[:2] == ["no more entries", "close everything"]
    assert "pass" in world.done  # les sorties partent quand même
    assert [log["log_level"] for log in logs if log["event"] == "simulated_session.stop_not_recorded"] == ["critical"]
    world.left = EMPTY
    world.clock.advance(1)
    world.session.step()
    assert [item.kind for item in world.ends] == [EndKind.NOT_CONSTATED]  # demande non écrite : jamais ordinaire


def test_an_end_that_cannot_be_recorded_is_raised(world: World) -> None:
    world.stopping()
    world.left = EMPTY
    world.failing["end recorded"] = OSError("panne")
    with pytest.raises(OSError, match="panne"):
        world.session.step()  # sans fin écrite, le démarrage suivant la dira non constatée


# --- perte du verrou, défaut ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("stopping", [False, True])
def test_a_lost_lock_stops_everything_at_once(world: World, stopping: bool) -> None:
    if stopping:
        world.stopping()
    world.locked = False
    with capture_logs() as logs:
        state = world.session.step()
    assert state.phase is Phase.LOCK_LOST
    assert world.done == []  # ni entrée, ni sortie, ni battement, ni fin : un autre tient peut-être la base
    assert [log["log_level"] for log in logs] == ["critical"]
    world.locked = True
    assert world.session.step().phase is Phase.LOCK_LOST  # jamais repris
    assert world.done == []


def test_a_defect_of_the_loop_ends_the_session_as_not_constated(world: World) -> None:
    world.health = PassHealth.STOPPED
    state = world.session.step()
    assert state.phase is Phase.ENDED
    [finished] = world.ends
    assert (finished.kind, finished.open_positions) == (EndKind.NOT_CONSTATED, 2)


def test_a_defect_while_stopping_is_never_an_ordinary_end(world: World) -> None:
    world.stopping()
    world.left, world.health = EMPTY, PassHealth.STOPPED
    world.session.step()
    assert [item.kind for item in world.ends] == [EndKind.NOT_CONSTATED]
