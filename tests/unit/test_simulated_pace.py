"""Débit d'une session simulée : la part ordinaire de la politique signée, jamais plus."""

from __future__ import annotations

from datetime import timedelta

import pytest

from tests.factories import NOW
from tests.simulation_support import SESSION
from tests.unit.test_compliance_rules import POLICY
from traderia.control_service.simulated_pace import SimulatedPace
from traderia.core.contracts.enums import RequestCategory
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit

TRADE = RequestCategory.TRADE
SHARE = POLICY.ordinary_per_minute(TRADE)


def left(pace: SimulatedPace, clock: FixedClock) -> int:
    found = pace.availability(SESSION, TRADE, clock.now())
    assert found is not None
    (remaining,) = found.remaining.values()
    return remaining


def test_each_sending_uses_one_place_for_one_minute() -> None:
    clock = FixedClock(NOW)
    pace = SimulatedPace(account_ref=SESSION, policy=POLICY, clock=clock)
    assert left(pace, clock) == SHARE > 0
    for index in range(SHARE):
        pace.sent()
        assert left(pace, clock) == SHARE - index - 1
        clock.advance(1)
    full = pace.availability(SESSION, TRADE, clock.now())
    assert full is not None and full.next_free_at == NOW + timedelta(minutes=1)
    clock.advance(60 - SHARE)
    assert left(pace, clock) == 1


def test_an_excess_waits_until_enough_places_are_free() -> None:
    """Les sorties ne sont jamais retenues : elles peuvent dépasser la part, et les entrées attendent plus longtemps."""
    clock = FixedClock(NOW)
    pace = SimulatedPace(account_ref=SESSION, policy=POLICY, clock=clock)
    for _ in range(SHARE + 2):
        pace.sent()
        clock.advance(1)
    found = pace.availability(SESSION, TRADE, clock.now())
    assert found is not None
    assert (list(found.remaining.values()), found.next_free_at) == ([0], NOW + timedelta(seconds=62))


@pytest.mark.parametrize(
    ("account", "category"),
    [("sim-s02", TRADE), *((SESSION, other) for other in RequestCategory if other is not TRADE)],
)
def test_it_knows_nothing_of_another_account_or_category(account: str, category: RequestCategory) -> None:
    pace = SimulatedPace(account_ref=SESSION, policy=POLICY, clock=FixedClock(NOW))
    assert pace.availability(account, category, NOW) is None
