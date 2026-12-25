"""Sous l'arrêt d'urgence, toute position se ferme par son numéro (``control_service.emergency_exits``)."""

from __future__ import annotations

from collections.abc import MutableMapping
from datetime import datetime, timedelta
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW
from traderia.control.exit_book import ExitEvent, ExitOpened, ExitStoreError, MemoryExitDutyStore
from traderia.control.position_identity import PositionNumbers
from traderia.control_service.emergency_exits import EmergencyExits
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.repeated_alerts import REPEAT
from traderia.core.contracts import KillSwitchCommand, KillSwitchState
from traderia.core.contracts.enums import KillSwitchLevel, KillSwitchOrigin, ManagementReason
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit

A = "xm-demo-a"
R = ManagementReason
CLOSE_ALL = KillSwitchLevel.CLOSE_ALL_AND_LOCK
HELD = (PositionNumbers(ticket=12, identifier=2), PositionNumbers(ticket=1, identifier=1))


class Journal(MemoryExitDutyStore):
    def __init__(self) -> None:
        super().__init__()
        self.broken = False

    def append(self, event: ExitEvent) -> int:
        if self.broken:
            raise ExitStoreError("coupure")
        return super().append(event)


class Stops:
    def __init__(self) -> None:
        self.level: KillSwitchLevel | None = KillSwitchLevel.NONE
        self.since = NOW

    def state(self, account_ref: str) -> KillSwitchState | None:
        assert account_ref == A
        return None if self.level is None else KillSwitchState(level=self.level, since=self.since)


def stop(at: datetime = NOW) -> KillSwitchCommand:
    return KillSwitchCommand(
        command_id=uuid7(), issued_at=at, level=CLOSE_ALL, origin=KillSwitchOrigin.OWNER_CLI, reason="essai"
    )


class Bench:
    def __init__(self) -> None:
        self.stops, self.copy, self.copies = Stops(), stop(), 0
        self.copied, self.now = True, 1000.0
        self.store = Journal()
        self.recovery = self.rebuilt()
        self.exits = self.new_exits()

    def rebuilt(self) -> ExitRecovery:
        recovery = ExitRecovery(self.store, FixedClock(NOW), accounts=frozenset({A}))
        assert recovery.rebuild()
        return recovery

    def new_exits(self, *, proven: bool = True) -> EmergencyExits:
        return EmergencyExits(
            self.recovery,
            account_ref=A,
            stops=self.stops,
            copied=self.read_copy,
            close_by_ticket_proven=proven,
            monotonic=lambda: self.now,
        )

    def read_copy(self, account_ref: str) -> KillSwitchCommand | None:
        self.copies += 1
        return self.copy if self.copied else None

    def decide(self, *, hedging: bool = True) -> bool:
        return self.exits.decide(HELD, hedging=hedging)

    def due(self) -> dict[int, tuple[ManagementReason, ...]]:
        book = self.recovery.book
        assert book is not None
        return {duty.position_ticket: book.reasons(A, duty.position_ticket) for duty in book.open_duties(A)}


@pytest.fixture
def bench() -> Bench:
    return Bench()


def said(logs: list[MutableMapping[str, Any]]) -> list[str]:
    return [entry["event"] for entry in logs if entry["log_level"] == "critical"]


def test_every_position_read_is_due_once(bench: Bench) -> None:
    bench.stops.level = CLOSE_ALL
    with capture_logs() as logs:
        for _ in range(3):
            assert bench.decide() is True
    assert bench.due() == {1: (R.KILL_SWITCH,), 12: (R.KILL_SWITCH,)}
    assert [type(event) for event in bench.store.events()] == [ExitOpened, ExitOpened]
    assert bench.exits.citable() == bench.copy.command_id
    assert said(logs) == ["emergency_exits.closing"]


@pytest.mark.parametrize("level", [level for level in KillSwitchLevel if level is not CLOSE_ALL])
def test_a_weaker_stop_closes_nothing_and_reads_no_copy(bench: Bench, level: KillSwitchLevel) -> None:
    bench.stops.level = level
    assert bench.decide() is True
    assert bench.due() == {} and bench.copies == 0


def test_an_unreadable_stop_is_a_failure(bench: Bench) -> None:
    """Une fermeture peut manquer : la boucle ne doit pas dire au gardien que tout va bien."""
    bench.stops.level = None
    with capture_logs() as logs:
        assert (bench.decide(), bench.decide()) == (False, False)
    assert bench.due() == {} and said(logs) == ["emergency_exits.stop_unread"]


def test_a_netting_account_is_never_touched(bench: Bench) -> None:
    bench.stops.level = CLOSE_ALL
    with capture_logs() as logs:
        assert bench.decide(hedging=False) is True
    assert bench.due() == {} and said(logs) == ["emergency_exits.not_hedging"]


def test_without_the_proof_that_a_close_by_number_works_nothing_is_written(bench: Bench) -> None:
    """XM, avant ``H-XM-CLOSE-BY-TICKET`` : le gardien ferme, le programme le dit."""
    bench.exits, bench.stops.level = bench.new_exits(proven=False), CLOSE_ALL
    with capture_logs() as logs:
        for _ in range(3):
            assert bench.decide() is True
    assert bench.due() == {} and bench.copies == 0 and bench.exits.citable() is None
    assert said(logs) == ["emergency_exits.close_by_ticket_unproven"]


def test_what_is_not_closed_is_said_every_five_minutes_and_its_end_too(bench: Bench) -> None:
    bench.stops.level = None
    with capture_logs() as logs:
        for _ in range(3):
            bench.decide()
            bench.now += REPEAT.total_seconds()
        bench.stops.level = KillSwitchLevel.NONE
        bench.decide()
        bench.decide()
    assert said(logs) == ["emergency_exits.stop_unread"] * 3
    ends = [entry for entry in logs if entry["event"] == "emergency_exits.cleared"]
    assert [entry["ended"] for entry in ends] == [["emergency_exits.stop_unread"]]


def test_without_its_copy_the_close_is_due_and_nothing_can_be_cited(bench: Bench) -> None:
    bench.stops.level, bench.copied = CLOSE_ALL, False
    with capture_logs() as logs:
        for _ in range(3):
            assert bench.decide() is True
    assert set(bench.due()) == {1, 12} and bench.exits.citable() is None
    assert said(logs) == ["emergency_exits.closing", "emergency_exits.stop_not_copied"]
    bench.copied = True
    bench.decide()
    assert bench.exits.citable() == bench.copy.command_id


def test_a_copy_unread_for_one_pass_does_not_lose_the_stop(bench: Bench) -> None:
    bench.stops.level = CLOSE_ALL
    bench.decide()
    bench.copied = False
    bench.decide()
    assert bench.exits.citable() == bench.copy.command_id


@pytest.mark.parametrize("level", [None, *(level for level in KillSwitchLevel if level is not CLOSE_ALL)])
def test_a_stop_lifted_or_unread_is_no_longer_cited_from_that_instant(
    bench: Bench, level: KillSwitchLevel | None
) -> None:
    """Le propriétaire a levé l'arrêt pour garder une position : elle ne se ferme pas. La fermeture reste due, donc
    alertée. Rien n'attend le passage suivant."""
    bench.stops.level = CLOSE_ALL
    bench.decide()
    bench.stops.level = level
    assert bench.exits.citable() is None
    bench.decide()
    assert set(bench.due()) == {1, 12} and bench.exits.citable() is None


def test_after_a_restart_a_lifted_stop_is_not_cited_either(bench: Bench) -> None:
    bench.stops.level = CLOSE_ALL
    bench.decide()
    bench.stops.level, bench.recovery = KillSwitchLevel.NONE, bench.rebuilt()
    bench.exits = bench.new_exits()
    bench.decide()
    assert set(bench.due()) == {1, 12} and bench.exits.citable() is None


def test_a_second_stop_is_cited_only_once_it_is_copied(bench: Bench) -> None:
    bench.stops.level = CLOSE_ALL
    bench.decide()
    later = NOW + timedelta(minutes=1)
    bench.stops.since, bench.copied = later, False  # levé, puis un autre posé
    assert bench.exits.citable() is None
    bench.decide()
    assert bench.exits.citable() is None
    bench.copy, bench.copied = stop(later), True
    bench.decide()
    assert bench.exits.citable() == bench.copy.command_id


def test_with_two_stops_the_one_in_force_is_cited_or_none(bench: Bench) -> None:
    """Le plus ancien est en vigueur ; seul le second a sa copie en base. La trace ne doit pas nommer l'autre."""
    first, bench.copy = bench.copy, stop(NOW + timedelta(minutes=1))
    bench.stops.level = CLOSE_ALL
    bench.decide()
    assert set(bench.due()) == {1, 12} and bench.exits.citable() is None
    bench.copy = first
    bench.decide()
    assert bench.exits.citable() == first.command_id


def test_a_close_the_book_did_not_keep_is_a_failure(bench: Bench) -> None:
    bench.stops.level, bench.store.broken = CLOSE_ALL, True
    assert bench.decide() is False
    bench.store.broken = False
    assert bench.decide() is True
    assert set(bench.due()) == {1, 12}
