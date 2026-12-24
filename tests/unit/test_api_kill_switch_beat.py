"""Arrêt d'urgence lu en base : « aucun arrêt » ne se dit que si le service de contrôle bat et se déclare en ordre ;
un arrêt actif reste montré dans tous les cas, ancien sinon. Même règle à l'API et à la veille des notifications."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta

import pytest

from tests.unit.test_api_read import NOW, FakeRepository, assembler
from traderia.api import read as r
from traderia.api.accounts import DeclaredAccounts
from traderia.api.ops import HeartbeatSettings, OpsHealth
from traderia.api.schemas import Availability, KillSwitchView
from traderia.api.views import Assembler
from traderia.cli import ops as cli_ops
from traderia.core.contracts import KillSwitchLevel
from traderia.core.ports import FixedClock
from traderia.notify.watchdog import KillSwitchReading

pytestmark = pytest.mark.unit

SINCE = NOW - timedelta(hours=1)
ACTIVE = ("PAUSE_ENTRIES", "CLOSE_ALL_AND_LOCK")
ENDPOINTS = ("risk", "integrity")

Rows = Sequence[r.ServiceRow] | Exception


def control(age_seconds: int, status: str = "running") -> r.ServiceRow:
    return r.ServiceRow("tia_control", status, NOW - timedelta(seconds=age_seconds), 1)


def stop(level: str) -> r.KillSwitchRow:
    return r.KillSwitchRow(level, SINCE, SINCE)


HEALTHY: Rows = (control(5),)
# Chaque cas : les lignes de service lues, et l'âge du dernier battement encore montré (``None`` : aucun).
NOT_HEALTHY: dict[str, tuple[Rows, int | None]] = {
    "absent": ((), None),
    "another_service": ((r.ServiceRow("tia_exec", "running", NOW, 1),), None),
    "old": ((control(30),), 30),
    "stopped": ((control(61),), 61),
    "says_degraded": ((control(5, "degraded"),), 5),
    "unreadable": (r.ReadUnavailableError("OperationalError", "08006"), None),
}


def view(endpoint: str, repo: FakeRepository) -> KillSwitchView:
    served = assembler(repo)
    return served.risk().kill_switch if endpoint == "risk" else served.integrity().kill_switch


@pytest.mark.parametrize("endpoint", ENDPOINTS)
def test_no_stop_is_said_with_a_healthy_service(endpoint: str) -> None:
    shown = view(endpoint, FakeRepository(service_rows=HEALTHY, kill=stop("NONE")))
    assert (shown.availability, shown.level, shown.since) == (Availability.AVAILABLE, "NONE", SINCE)
    assert shown.service_beat_at == NOW - timedelta(seconds=5)


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("case", sorted(NOT_HEALTHY))
def test_no_stop_is_never_said_without_a_healthy_service(endpoint: str, case: str) -> None:
    rows, _ = NOT_HEALTHY[case]
    shown = view(endpoint, FakeRepository(service_rows=rows, kill=stop("NONE")))
    assert shown.availability is Availability.UNKNOWN
    assert (shown.level, shown.since, shown.recorded_at) == (None, None, None)


@pytest.mark.parametrize("endpoint", ENDPOINTS)
@pytest.mark.parametrize("level", ACTIVE)
def test_an_active_stop_is_shown_with_a_healthy_service(endpoint: str, level: str) -> None:
    shown = view(endpoint, FakeRepository(service_rows=HEALTHY, kill=stop(level)))
    assert (shown.availability, shown.level, shown.since) == (Availability.AVAILABLE, level, SINCE)


@pytest.mark.parametrize("level", ACTIVE)
@pytest.mark.parametrize("case", sorted(NOT_HEALTHY))
def test_an_active_stop_stays_shown_as_old_without_a_healthy_service(level: str, case: str) -> None:
    rows, beat_age = NOT_HEALTHY[case]
    shown = view("risk", FakeRepository(service_rows=rows, kill=stop(level)))
    assert (shown.availability, shown.level, shown.since) == (Availability.STALE, level, SINCE)
    assert shown.service_beat_at == (None if beat_age is None else NOW - timedelta(seconds=beat_age))


def test_one_second_before_the_delay_the_service_is_still_healthy() -> None:
    shown = view("risk", FakeRepository(service_rows=(control(29),), kill=stop("NONE")))
    assert (shown.availability, shown.level) == (Availability.AVAILABLE, "NONE")


def test_the_delay_is_the_configured_one() -> None:
    repo = FakeRepository(service_rows=(control(100),), kill=stop("NONE"))
    served = Assembler(
        repo,
        FixedClock(NOW),
        lambda: DeclaredAccounts(Availability.NOT_DEPLOYED),
        heartbeat=HeartbeatSettings(degraded_after_seconds=120, stopped_after_seconds=240),
    )
    assert served.risk().kill_switch.level == "NONE"


def test_no_row_stays_not_deployed() -> None:
    shown = view("risk", FakeRepository(service_rows=HEALTHY))
    assert (shown.availability, shown.level) == (Availability.NOT_DEPLOYED, None)


def reading(repo: FakeRepository, *, with_health: bool = True) -> KillSwitchReading:
    health = OpsHealth(repo, FixedClock(NOW), HeartbeatSettings()).health if with_health else None
    return cli_ops.read_kill_switch(repo, health)


def test_the_watch_reads_no_stop_from_a_healthy_service_only() -> None:
    unread = KillSwitchReading(level=None, since=None)
    healthy = FakeRepository(service_rows=HEALTHY, kill=stop("NONE"))
    assert reading(healthy) == KillSwitchReading(level=KillSwitchLevel.NONE, since=SINCE)
    assert reading(healthy, with_health=False) == unread
    for rows, _ in NOT_HEALTHY.values():
        assert reading(FakeRepository(service_rows=rows, kill=stop("NONE"))) == unread


@pytest.mark.parametrize("level", ACTIVE)
def test_the_watch_keeps_an_active_stop_whatever_the_service_says(level: str) -> None:
    expected = KillSwitchReading(level=KillSwitchLevel(level), since=SINCE)
    for rows, _ in NOT_HEALTHY.values():
        assert reading(FakeRepository(service_rows=rows, kill=stop(level))) == expected
    assert reading(FakeRepository(kill=stop(level)), with_health=False) == expected
