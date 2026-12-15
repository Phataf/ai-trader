"""Boucle du gardien côté Python (jalon 1.8.2) : battement de cœur et accord des verrous, sans terminal."""

from __future__ import annotations

import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest

from traderia.core.contracts import Heartbeat, KillSwitchState
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.core.ports import FixedClock
from traderia.mt5.guardian_bridge import ConnectorState, GuardianFiles, HeartbeatWriter
from traderia.mt5.guardian_loop import GuardianLoop

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 14, 10, 0, tzinfo=UTC)
A, B = "xm-demo-a", "xm-demo-b"
L = KillSwitchLevel


class Switch:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.levels: dict[str, KillSwitchLevel | None] = {A: L.NONE, B: L.NONE}
        self.failures: tuple[str, ...] = ()

    def state(self, account_ref: str) -> KillSwitchState | None:
        self.calls.append(f"state:{account_ref}")
        level = self.levels[account_ref]
        return None if level is None else KillSwitchState(level=level, since=NOW)

    def sync(self) -> tuple[str, ...]:
        self.calls.append("sync")
        return self.failures


class Desk:
    def __init__(self, root: Path) -> None:
        self.clock = FixedClock(NOW)
        self.switch = Switch()
        self.files = {ref: GuardianFiles(root, login) for ref, login in ((A, 51234567), (B, 51234568))}
        self.connector: dict[str, ConnectorState] = {A: "CONNECTED", B: "DEGRADED"}
        self.loop = GuardianLoop(
            switch=self.switch,
            writers={ref: HeartbeatWriter(files, self.clock) for ref, files in self.files.items()},
            connector_state=self.connector.__getitem__,
            clock=self.clock,
        )

    def beat(self, account: str = A) -> Heartbeat:
        return Heartbeat.model_validate_json(self.files[account].heartbeat_path.read_bytes())


@pytest.fixture
def desk(tmp_path: Path) -> Iterator[Desk]:
    yield Desk(tmp_path)


def test_a_beat_every_five_seconds_with_the_level_in_force(desk: Desk) -> None:
    assert desk.loop.tick() == ()
    assert (desk.beat(A).connector_state, desk.beat(B).connector_state) == ("CONNECTED", "DEGRADED")
    assert desk.beat().kill_level is L.NONE
    desk.switch.levels[A] = L.CLOSE_ALL_AND_LOCK
    desk.clock.advance(4)
    desk.loop.tick()
    assert desk.beat().seq == 0
    desk.clock.advance(1)
    desk.loop.tick()
    assert (desk.beat().seq, desk.beat().kill_level, desk.beat(B).kill_level) == (1, L.CLOSE_ALL_AND_LOCK, L.NONE)


def test_an_unknown_state_is_published_as_a_pause(desk: Desk) -> None:
    desk.switch.levels[A] = None
    desk.loop.tick()
    assert desk.beat().kill_level is L.PAUSE_ENTRIES


def test_the_beat_does_not_wait_for_the_sync(desk: Desk) -> None:
    desk.loop.tick()
    assert desk.switch.calls == [f"state:{A}", f"state:{B}", "sync"]


def test_failures_are_returned_and_one_account_does_not_stop_the_other(
    desk: Desk, monkeypatch: pytest.MonkeyPatch
) -> None:
    desk.switch.failures = ("verrou en échec",)
    original = Path.read_bytes
    broken = desk.loop._writers[A]

    def refuse(*_: object) -> Heartbeat:
        from traderia.mt5.guardian_bridge import GuardianFileError  # noqa: PLC0415

        raise GuardianFileError("écriture impossible (battement) : PermissionError")

    monkeypatch.setattr(broken, "beat", refuse)
    failures = desk.loop.tick()
    assert len(failures) == 2
    assert A in failures[0]
    assert "verrou en échec" in failures[1]
    assert original(desk.files[B].heartbeat_path)
    assert not any("5123456" in failure for failure in failures)


def test_a_clock_going_back_does_not_silence_the_beat(desk: Desk) -> None:
    desk.loop.tick()
    desk.clock.advance(-3600)
    desk.loop.tick()
    assert desk.beat().seq == 1


def test_the_loop_stops_on_request(desk: Desk) -> None:
    stop = threading.Event()
    seen: list[tuple[str, ...]] = []

    def report(failures: tuple[str, ...]) -> None:
        seen.append(failures)
        stop.set()

    desk.switch.failures = ("verrou en échec",)
    desk.loop.run(stop, on_failure=report, period_seconds=0.01)
    assert seen == [("verrou en échec",)]
    assert desk.beat().connector_state == "STOPPING"
