"""Sous l'arrêt d'urgence, les ordres d'ouverture en attente (``control_service.emergency_exits.EmergencyCancels``)."""

from __future__ import annotations

from datetime import timedelta

import pytest

from tests.factories import NOW
from tests.unit.test_control_service_emergency_exits import CLOSE_ALL, A, Stops, stop
from traderia.control_service.emergency_exits import EmergencyCancels
from traderia.core.contracts import KillSwitchCommand
from traderia.core.contracts.enums import KillSwitchLevel

pytestmark = pytest.mark.unit


class Bench:
    def __init__(self) -> None:
        self.stops, self.hedging = Stops(), True
        self.copy: KillSwitchCommand | None = stop()
        self.copies = 0
        self.cancels = EmergencyCancels(
            account_ref=A, stops=self.stops, copied=self.read_copy, hedging=lambda: self.hedging
        )

    def read_copy(self, account_ref: str) -> KillSwitchCommand | None:
        assert account_ref == A
        self.copies += 1
        return self.copy


@pytest.fixture
def bench() -> Bench:
    return Bench()


def test_the_stop_that_closes_all_cancels_without_any_proof_about_the_closes(bench: Bench) -> None:
    bench.stops.level = CLOSE_ALL
    assert bench.copy is not None
    assert bench.cancels.acting() and bench.cancels.citable() == bench.copy.command_id


@pytest.mark.parametrize("level", [level for level in KillSwitchLevel if level is not CLOSE_ALL])
def test_a_weaker_stop_cancels_nothing_and_reads_no_copy(bench: Bench, level: KillSwitchLevel) -> None:
    bench.stops.level = level
    assert not bench.cancels.acting() and bench.cancels.citable() is None and bench.copies == 0


def test_a_netting_account_is_never_touched(bench: Bench) -> None:
    bench.stops.level, bench.hedging = CLOSE_ALL, False
    assert not bench.cancels.acting() and bench.cancels.citable() is None and bench.copies == 0


def test_without_the_copy_in_the_base_nothing_is_cited(bench: Bench) -> None:
    bench.stops.level, copy, bench.copy = CLOSE_ALL, bench.copy, None
    assert bench.cancels.acting() and bench.cancels.citable() is None
    bench.copy = copy
    assert copy is not None
    assert bench.cancels.acting() and bench.cancels.citable() == copy.command_id
    bench.copy = None  # une lecture de la base manque : la copie déjà vue reste vraie
    assert bench.cancels.acting() and bench.cancels.citable() == copy.command_id


def test_an_unreadable_stop_keeps_the_orders_due_and_signs_nothing(bench: Bench) -> None:
    bench.stops.level = CLOSE_ALL
    assert bench.cancels.acting()
    bench.stops.level = None
    assert bench.cancels.acting() and bench.cancels.citable() is None


def test_a_lifted_stop_ends_it(bench: Bench) -> None:
    bench.stops.level = CLOSE_ALL
    assert bench.cancels.acting()
    bench.stops.level = KillSwitchLevel.NONE
    assert bench.cancels.citable() is None  # avant même le passage suivant
    assert not bench.cancels.acting()


def test_the_copy_of_another_stop_is_never_cited(bench: Bench) -> None:
    bench.stops.level, bench.stops.since = CLOSE_ALL, NOW + timedelta(minutes=1)
    assert bench.cancels.acting() and bench.cancels.citable() is None
