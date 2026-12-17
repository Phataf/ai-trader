"""Chien de garde du jalon 1.9 : il observe et notifie les transitions d'état ; il ne redémarre rien. Tests d'abord."""

from __future__ import annotations

import ast
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

import pytest

from traderia.core.contracts import ClockCheck, OpsHealthReport, ServiceHealth, ServiceState
from traderia.core.contracts.ops import OPS_SERVICES
from traderia.core.ports import FixedClock
from traderia.notify.delivery import DeliveryOutcome, DeliveryStatus, LogNotifier, Notifier
from traderia.notify.messages import CLOCK_UNQUALIFIED_MARK, Notification, NotificationKind, render, state_changed
from traderia.notify.watchdog import Watchdog

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
START = datetime(2026, 12, 16, 13, 20, tzinfo=UTC)


class Recorder:
    def __init__(self) -> None:
        self.sent: list[Notification] = []

    def send(self, notification: Notification) -> DeliveryOutcome:
        self.sent.append(notification)
        return DeliveryOutcome(DeliveryStatus.SENT, 1, None)


def report(
    clock: FixedClock, states: dict[str, ServiceState] | None = None, check: ClockCheck = ClockCheck.UNQUALIFIED
) -> OpsHealthReport:
    now = clock.now()
    chosen = states or {}
    services = tuple(
        ServiceHealth(
            service=name,
            state=chosen.get(name, ServiceState.UNKNOWN),
            last_beat_utc=None if chosen.get(name, ServiceState.UNKNOWN) is ServiceState.UNKNOWN else now,
        )
        for name in OPS_SERVICES
    )
    return OpsHealthReport(
        generated_at_utc=now, degraded_after_seconds=30, stopped_after_seconds=60, clock_check=check, services=services
    )


class Script:
    """Suite de relevés préparés ; chaque appel rend le suivant."""

    def __init__(self, reports: list[OpsHealthReport]) -> None:
        self._reports: Iterator[OpsHealthReport] = iter(reports)

    def __call__(self) -> OpsHealthReport:
        return next(self._reports)


def test_first_reading_is_a_silent_baseline() -> None:
    clock = FixedClock(START)
    rec = Recorder()
    dog = Watchdog(Script([report(clock, {"tia_exec": ServiceState.STOPPED})]), rec, clock)
    tick = dog.tick()
    assert tick.baseline and tick.transitions == () and rec.sent == []


def test_each_transition_is_notified_once_with_the_report_time() -> None:
    clock = FixedClock(START)
    rec = Recorder()
    first = report(clock, {"tia_exec": ServiceState.OK, "tia_ops": ServiceState.OK})
    clock.advance(30)
    second = report(clock, {"tia_exec": ServiceState.DEGRADED, "tia_ops": ServiceState.OK})
    clock.advance(30)
    third = report(clock, {"tia_exec": ServiceState.DEGRADED, "tia_ops": ServiceState.OK})
    dog = Watchdog(Script([first, second, third]), rec, clock)
    dog.tick()
    tick = dog.tick()
    assert [(t.service, t.previous, t.current) for t in tick.transitions] == [
        ("tia_exec", ServiceState.OK, ServiceState.DEGRADED)
    ]
    assert len(rec.sent) == 1
    sent = rec.sent[0]
    assert sent.kind is NotificationKind.STATE and sent.service == "tia_exec" and sent.state is ServiceState.DEGRADED
    assert sent.occurred_at == second.generated_at_utc
    assert dog.tick().transitions == () and len(rec.sent) == 1


def test_unqualified_clock_marks_known_states_only() -> None:
    clock = FixedClock(START)
    rec = Recorder()
    dog = Watchdog(
        Script(
            [
                report(clock, {"tia_exec": ServiceState.OK, "tia_ops": ServiceState.OK}),
                report(clock, {"tia_exec": ServiceState.STOPPED}),  # tia_ops devient UNKNOWN (absence)
            ]
        ),
        rec,
        clock,
    )
    dog.tick()
    dog.tick()
    marks = {n.service: n.clock_unqualified for n in rec.sent}
    assert marks == {"tia_exec": True, "tia_ops": False}
    assert CLOCK_UNQUALIFIED_MARK in render(next(n for n in rec.sent if n.service == "tia_exec"))


def test_active_clock_adds_no_mark() -> None:
    clock = FixedClock(START)
    rec = Recorder()
    dog = Watchdog(
        Script(
            [
                report(clock, {"tia_exec": ServiceState.OK}, ClockCheck.ACTIVE),
                report(clock, {"tia_exec": ServiceState.STOPPED}, ClockCheck.ACTIVE),
            ]
        ),
        rec,
        clock,
    )
    dog.tick()
    dog.tick()
    assert [n.clock_unqualified for n in rec.sent] == [False]


def test_instance_id_is_a_uuid7_per_start() -> None:
    clock = FixedClock(START)
    a = Watchdog(Script([]), Recorder(), clock)
    b = Watchdog(Script([]), Recorder(), clock)
    assert isinstance(a.instance_id, UUID) and a.instance_id.version == 7
    assert a.instance_id != b.instance_id


def test_run_ticks_until_stop_requested() -> None:
    clock = FixedClock(START)
    reports = [report(clock) for _ in range(3)]
    waits: list[float] = []

    def wait(seconds: float) -> bool:
        waits.append(seconds)
        return len(waits) >= 3  # arrêt demandé au troisième délai

    dog = Watchdog(Script(reports), Recorder(), clock)
    assert dog.run(interval_seconds=30, wait=wait) == 3
    assert waits == [30, 30, 30]


@pytest.mark.parametrize("interval", [0, -1, float("nan"), float("inf"), 3601])
def test_run_refuses_an_invalid_interval(interval: float) -> None:
    dog = Watchdog(Script([]), Recorder(), FixedClock(START))
    with pytest.raises(ValueError, match="intervalle"):
        dog.run(interval_seconds=interval, wait=lambda _s: True)


def test_log_notifier_satisfies_the_port_and_sends_nothing_outside() -> None:
    notifier = LogNotifier()
    assert isinstance(notifier, Notifier)
    clock = FixedClock(START)
    outcome = Watchdog(Script([report(clock)]), notifier, clock).tick()
    assert outcome.baseline
    assert notifier.send(state_changed("tia_exec", ServiceState.OK, START)) == DeliveryOutcome(
        DeliveryStatus.SENT, 0, None
    )


FORBIDDEN_MODULES = {"subprocess", "signal", "ctypes", "win32service", "win32serviceutil", "psutil", "multiprocessing"}
FORBIDDEN_CALLS = {"system", "popen", "kill", "startfile", "execv", "execve", "spawnv", "_exit", "abort"}


def test_watchdog_restarts_nothing() -> None:
    """Le redémarrage relève du gestionnaire de services Windows (chantier 6) : aucun moyen d'agir sur un processus."""
    tree = ast.parse((ROOT / "src" / "traderia" / "notify" / "watchdog.py").read_text(encoding="utf-8"))
    modules: set[str] = set()
    calls: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom):
            modules.add(("." * node.level) + (node.module or ""))
        elif isinstance(node, ast.Call):
            if isinstance(node.func, ast.Attribute):
                calls.add(node.func.attr)
            elif isinstance(node.func, ast.Name):
                calls.add(node.func.id)
    roots = {m.split(".")[0] for m in modules}
    assert not roots & (FORBIDDEN_MODULES | {"os"})
    assert not calls & (FORBIDDEN_CALLS | {"__import__", "exec", "eval"})
    assert not any(m.startswith(("traderia.control", "traderia.mt5", "traderia.vault")) for m in modules)


def test_transition_back_from_unknown_is_notified_after_baseline() -> None:
    clock = FixedClock(START)
    rec = Recorder()
    dog = Watchdog(Script([report(clock), report(clock, {"tia_lab": ServiceState.STARTING})]), rec, clock)
    dog.tick()
    clock.advance(10)
    tick = dog.tick()
    assert [(t.service, t.current) for t in tick.transitions] == [("tia_lab", ServiceState.STARTING)]
