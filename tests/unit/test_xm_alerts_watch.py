"""Ce que vaut la dernière lecture des alertes, et quand le dire (``control_service.xm_alerts_watch``, ADR 0058).

Ici, les règles seules, sans fil ni disque. Leur branchement se prouve dans ``test_xm_alerts.py``. Les durées sont
écrites dans l'essai, jamais lues dans le module : un nombre changé là-bas doit rougir ici."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath, PureWindowsPath
from typing import Any

import pytest
from structlog.testing import capture_logs

from traderia.control.alerts_gate import AlertsAbsent, AlertsFacts
from traderia.control_service.xm_alerts_watch import (
    AlertsPathError,
    AlertsWatch,
    ReaderThread,
    Reading,
    require_fixed_drive,
)
from traderia.core.contracts.enums import DataOrigin

pytestmark = pytest.mark.unit

ACCOUNT = "sim-s01"
T0 = datetime(2026, 12, 24, 9, 0, tzinfo=UTC)
READING_LIMIT = 5
STILL_CLOSED = 600
AGAIN = 300
FIXED = 3  # réponse de Windows pour un disque fixe

ALIVE = ReaderThread(started=True, alive=True, stopping=False, error_type=None)
DEAD = replace(ALIVE, alive=False, error_type="OSError")


class Bench:
    """Les deux horloges avancent ensemble. ``last`` : une lecture neuve à chaque appel, sauf si l'essai la fige."""

    def __init__(self) -> None:
        self.elapsed = 0.0
        self.found: AlertsAbsent | None = None  # ``None`` : un bon fichier, écrit à l'instant
        self.frozen: Reading | None = None
        self.reader = ALIVE
        self.watch = AlertsWatch(account_ref=ACCOUNT, data_origin=DataOrigin.SIMULATED, monotonic=self.monotonic)

    def monotonic(self) -> float:
        return 100.0 + self.elapsed

    def now(self) -> datetime:
        return T0 + timedelta(seconds=self.elapsed)

    def reading(self) -> Reading:
        good = AlertsFacts(
            account_ref=ACCOUNT,
            data_origin=DataOrigin.SIMULATED,
            checked_at=self.now(),
            remote_accepted_at=T0 - timedelta(hours=1),
            remote_failing_since=None,
        )
        return Reading(self.monotonic(), good if self.found is None else self.found)

    def judged(self) -> tuple[str, ...]:
        last = self.reading() if self.frozen is None else self.frozen
        return self.watch.judged(last, now=self.now(), monotonic=self.monotonic(), reader=self.reader)


@pytest.fixture
def bench() -> Bench:
    return Bench()


def said(act: Callable[[], object]) -> list[dict[str, Any]]:
    with capture_logs() as logs:
        act()
    return [dict(log) for log in logs]


def told(bench: Bench, first: int, last: int) -> list[tuple[int, dict[str, Any]]]:
    """Un appel par seconde, bornes comprises ; chaque ligne critique avec sa seconde."""
    lines: list[tuple[int, dict[str, Any]]] = []
    for second in range(first, last + 1):
        bench.elapsed = float(second)
        lines += [(second, one) for one in said(bench.judged) if one["log_level"] == "critical"]
    return lines


# --- ce que vaut une lecture ------------------------------------------------------------------------------------------


def test_before_any_reading_the_entries_are_closed(bench: Bench) -> None:
    doubts = bench.watch.judged(None, now=bench.now(), monotonic=bench.monotonic(), reader=ALIVE)
    assert doubts == ("ALERTS_FILE_UNREADABLE",)


def test_a_reading_counts_for_five_seconds_after_its_start(bench: Bench) -> None:
    bench.frozen = bench.reading()
    bench.elapsed = READING_LIMIT - 0.1
    assert bench.judged() == ()
    bench.elapsed = READING_LIMIT
    assert bench.judged() == ("ALERTS_FILE_UNREADABLE",)


def test_the_memory_is_kept_from_one_call_to_the_next(bench: Bench) -> None:
    """L'heure du poste recule de trente secondes. Le relevé, vieux d'une minute, ne tombe pas dans le futur : seul
    l'appel d'avant peut le montrer."""
    good = bench.reading().found
    assert isinstance(good, AlertsFacts)
    last = Reading(bench.monotonic(), replace(good, checked_at=T0 - timedelta(minutes=1)))

    def judged(now: datetime) -> tuple[str, ...]:
        return bench.watch.judged(last, now=now, monotonic=bench.monotonic(), reader=ALIVE)

    assert judged(T0) == ()
    assert judged(T0 - timedelta(seconds=30)) == ("ALERTS_CLOCK",)


# --- ce qui se dit ----------------------------------------------------------------------------------------------------


def test_each_change_is_told_once(bench: Bench) -> None:
    line = {"log_level": "warning", "event": "xm_alerts.entries_closed", "account_ref": ACCOUNT}
    bench.found = AlertsAbsent.MISSING
    assert said(bench.judged) == [{**line, "reasons": ["ALERTS_FILE_MISSING"]}]
    assert said(bench.judged) == []
    bench.found = AlertsAbsent.UNREADABLE
    assert said(bench.judged) == [{**line, "reasons": ["ALERTS_FILE_UNREADABLE"]}]
    bench.found = None
    assert said(bench.judged) == [{"log_level": "info", "event": "xm_alerts.proven", "account_ref": ACCOUNT}]
    assert said(bench.judged) == []


def closed(seconds: int) -> dict[str, Any]:
    return {
        "log_level": "critical",
        "event": "xm_alerts.still_closed",
        "account_ref": ACCOUNT,
        "closed_seconds": seconds,
        "reasons": ["ALERTS_FILE_MISSING"],
    }


def test_entries_closed_for_ten_minutes_are_told_then_every_five(bench: Bench) -> None:
    bench.found = AlertsAbsent.MISSING
    second = STILL_CLOSED + AGAIN
    assert told(bench, 0, second) == [(STILL_CLOSED, closed(STILL_CLOSED)), (second, closed(second))]
    bench.found = None
    bench.judged()
    bench.found = AlertsAbsent.MISSING
    assert told(bench, second + 1, second + STILL_CLOSED) == []  # le compte repart


def test_a_dead_reader_is_told_every_five_minutes_and_alone(bench: Bench) -> None:
    """Rien ne la finit : ``still_closed`` ne dirait rien de plus."""
    bench.frozen, bench.reader = bench.reading(), DEAD
    line = {
        "log_level": "critical",
        "event": "xm_alerts.reader_dead",
        "account_ref": ACCOUNT,
        "error_type": "OSError",
    }
    assert told(bench, 0, 3 * AGAIN) == [(second, line) for second in (0, 300, 600, 900)]


@pytest.mark.parametrize(
    "reader",
    [
        ALIVE,
        replace(DEAD, started=False),  # pas encore démarré
        replace(DEAD, stopping=True),  # l'arrêt est demandé : il a fini, c'est voulu
        replace(ALIVE, stopping=True),
    ],
)
def test_only_an_unwanted_end_is_a_dead_reader(bench: Bench, reader: ReaderThread) -> None:
    bench.reader = reader
    assert told(bench, 0, 1) == []


# --- le disque --------------------------------------------------------------------------------------------------------


def test_a_fixed_drive_is_accepted() -> None:
    asked: list[str] = []

    def kind(root: str) -> int:
        asked.append(root)
        return FIXED

    require_fixed_drive(PureWindowsPath(r"C:\alertes\alertes.json"), kind)
    assert asked == ["C:\\"]


@pytest.mark.parametrize("kind", [0, 1, 2, 4, 5, 6])
def test_any_other_drive_is_refused(kind: int) -> None:
    """4 : un partage sous une lettre de lecteur. 2 : une clé, qui peut se figer aussi."""
    with pytest.raises(AlertsPathError):
        require_fixed_drive(PureWindowsPath(r"Z:\alertes.json"), lambda root: kind)


@pytest.mark.parametrize(
    "path",
    [
        PureWindowsPath("alertes.json"),
        PureWindowsPath(r"\\poste\partage\alertes.json"),
        PureWindowsPath(r"\\?\UNC\poste\partage\alertes.json"),
        PurePosixPath("//poste/partage/alertes.json"),
    ],
)
def test_a_share_or_a_relative_path_is_refused_without_a_question(path: PureWindowsPath | PurePosixPath) -> None:
    def never(root: str) -> int:
        raise AssertionError("aucune question à Windows sur ce chemin")

    with pytest.raises(AlertsPathError):
        require_fixed_drive(path, never)
