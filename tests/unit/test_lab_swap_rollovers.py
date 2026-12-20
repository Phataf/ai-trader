"""Passages des swaps comptés en UTC (H-BT-04) : la minute de passage et le jour de la semaine se lisent sur l'instant
converti en UTC, jamais dans le fuseau qu'il porte. Fuseaux fictifs de ``test_lab_utc_instants`` ; données fictives.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, tzinfo

import pytest

from tests.unit.test_lab_utc_instants import CHANGE_DAYS, ZONE_IDS, ZONES
from traderia.lab.backtest import BacktestError
from traderia.lab.backtest.engine import rollover_moments

MINUTES = (0, 1260, 1320)
"""Minuit UTC, et deux minutes de passage fictives (21 h et 22 h UTC)."""


def expected(start: datetime, through: datetime, minute: int) -> tuple[datetime, ...]:
    """Oracle indépendant : chaque jour UTC, à ``minute``, strictement après ``start`` et jusqu'à ``through``."""
    first = datetime.combine(start.astimezone(UTC).date(), datetime.min.time(), UTC) - timedelta(days=1)
    moments = (first + timedelta(days=day, minutes=minute) for day in range(30))
    return tuple(moment for moment in moments if start < moment <= through)


def windows() -> list[tuple[datetime, datetime]]:
    """Une semaine autour de chaque jour de changement d'heure, ouverte et close à des heures quelconques."""
    return [(change - timedelta(days=3, hours=-7), change + timedelta(days=4, hours=13)) for change in CHANGE_DAYS]


@pytest.mark.parametrize("zone", ZONES, ids=ZONE_IDS)
@pytest.mark.parametrize("minute", MINUTES)
def test_rollovers_are_the_same_utc_instants_in_every_zone(zone: tzinfo, minute: int) -> None:
    for start, through in windows():
        found = rollover_moments(start.astimezone(zone), through.astimezone(zone), minute)
        assert found == expected(start, through, minute), (zone, start, minute)
        assert all(moment.tzinfo is UTC for moment in found)
        # jour de la semaine lu en UTC : il fixe la nuit triple et les nuits sans swap (week-end)
        assert [moment.weekday() for moment in found] == [
            moment.weekday() for moment in expected(start, through, minute)
        ]


def test_a_rollover_on_the_opening_instant_is_not_counted() -> None:
    start = datetime(2026, 3, 9, 22, 0, tzinfo=UTC)
    assert rollover_moments(start, start + timedelta(days=1), 1320) == (start + timedelta(days=1),)


@pytest.mark.parametrize(
    ("start", "through"),
    [
        (datetime(2026, 3, 9, 10, 0, tzinfo=UTC).replace(tzinfo=None), datetime(2026, 3, 12, 10, 0, tzinfo=UTC)),
        (datetime(2026, 3, 9, 10, 0, tzinfo=UTC), datetime(2026, 3, 12, 10, 0, tzinfo=UTC).replace(tzinfo=None)),
    ],
)
def test_an_instant_without_zone_is_refused_never_interpreted(start: datetime, through: datetime) -> None:
    with pytest.raises(BacktestError, match="sans fuseau"):
        rollover_moments(start, through, 1320)
