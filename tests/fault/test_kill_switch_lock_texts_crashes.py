"""Service tué pendant qu'il garde les textes d'un verrou : rien ne se perd, la synchronisation suivante termine."""

from __future__ import annotations

import contextlib
from pathlib import Path

import pytest

from tests.fault.test_kill_switch_crashes import Killed, kill_at, settle
from tests.unit.test_control_kill_switch import A
from tests.unit.test_control_kill_switch_lock_texts import Desk, pairs
from traderia.core.contracts import KillSwitchCommand
from traderia.core.contracts.enums import KillSwitchLevel, KillSwitchOrigin

PAUSE, CLOSE = KillSwitchLevel.PAUSE_ENTRIES, KillSwitchLevel.CLOSE_ALL_AND_LOCK
GESTURES = 30


def test_a_stop_makes_fewer_disk_gestures_than_the_cases_below(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    desk = Desk(tmp_path)
    count = kill_at(monkeypatch, 0, after=False)
    desk.stop(CLOSE, A)
    assert 0 < count[0] < GESTURES and len(desk.kept()) == 1


@pytest.mark.parametrize("after", [False, True], ids=["avant", "apres"])
@pytest.mark.parametrize("step", range(1, GESTURES))
def test_a_service_killed_at_any_gesture_keeps_the_texts_at_the_next_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: int, after: bool
) -> None:
    desk = Desk(tmp_path)
    with monkeypatch.context() as patch:
        kill_at(patch, step, after=after)
        with contextlib.suppress(Killed):
            desk.stop(CLOSE, A)
    if desk.lock_level() is None:
        return  # tué avant le verrou : l'arrêt n'a pas eu lieu, et l'appelant ne l'a pas cru en place
    settle(desk)
    assert desk.level() is CLOSE and pairs(desk.kept()) == [desk.on_disk()]


# --- les deux cas où cette ligne ajoute des gestes à un arrêt ou à une levée ------------------------------------------


def lifting_over_a_weaker_stop(desk: Desk) -> KillSwitchCommand:
    """L'arrêt faible n'a jamais été sur le disque : il y vient à la levée du fort, et ses textes avec lui."""
    strong = desk.stop(CLOSE, A)
    desk.clock.advance(1)
    desk.stop(PAUSE, A)
    return strong


def test_these_two_cases_also_make_fewer_gestures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("stop", "lift"):
        (tmp_path / name).mkdir()
        desk = Desk(tmp_path / name)
        if name == "lift":
            strong = lifting_over_a_weaker_stop(desk)
        else:
            desk.guardian_writes()
        with monkeypatch.context() as patch:
            count = kill_at(patch, 0, after=False)
            if name == "lift":
                assert desk.rearm(strong, A) == ()
            else:
                desk.stop(CLOSE, A)
        assert 0 < count[0] < GESTURES


@pytest.mark.parametrize("after", [False, True], ids=["avant", "apres"])
@pytest.mark.parametrize("step", range(1, GESTURES))
def test_a_stop_killed_over_a_guardian_lock_keeps_both(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: int, after: bool
) -> None:
    desk = Desk(tmp_path)
    desk.guardian_writes()
    with monkeypatch.context() as patch:
        kill_at(patch, step, after=after)
        with contextlib.suppress(Killed):
            desk.stop(CLOSE, A)
    settle(desk)
    assert desk.level() is CLOSE and desk.on_disk() in pairs(desk.kept())
    assert KillSwitchOrigin.GUARDIAN in {one.origin for one in desk.switch.active_stops(A)}


@pytest.mark.parametrize("after", [False, True], ids=["avant", "apres"])
@pytest.mark.parametrize("step", range(1, GESTURES))
def test_a_lift_killed_leaves_the_right_lock_with_its_texts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, step: int, after: bool
) -> None:
    desk = Desk(tmp_path)
    strong = lifting_over_a_weaker_stop(desk)
    with monkeypatch.context() as patch:
        kill_at(patch, step, after=after)
        with contextlib.suppress(Killed):
            desk.rearm(strong, A)
    settle(desk)
    active = {one.command_id for one in desk.switch.active_stops(A)}
    expected = CLOSE if strong.command_id in active else PAUSE
    assert (desk.level(), desk.lock_level()) == (expected, expected)
    assert desk.on_disk() in pairs(desk.kept())
