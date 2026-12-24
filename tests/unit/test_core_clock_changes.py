"""Un intervalle franchit-il un changement d'heure, aux États-Unis ou en Europe ? (``traderia.core.clock_changes``)

Les dates attendues se calculent ici depuis la règle publique (deuxième dimanche de mars, dernier dimanche d'octobre),
jamais depuis le module ni depuis une liste.
"""

from __future__ import annotations

import ast
import inspect
from datetime import UTC, date, datetime, timedelta

import pytest

from traderia.core import clock_changes
from traderia.core.clock_changes import ClockRulesMissingError, crosses_clock_change

pytestmark = pytest.mark.unit

SECOND = timedelta(seconds=1)
HOUR = timedelta(hours=1)


def sunday(year: int, month: int, rank: int) -> date:
    """``rank`` : 1 pour le premier dimanche du mois, -1 pour le dernier."""
    days = [date(year, month, day) for day in range(1, 32) if day <= 30 or month in {3, 10}]
    return [day for day in days if day.isoweekday() == 7][rank - 1 if rank > 0 else rank]


def at(day: date, hour: int) -> datetime:
    return datetime(day.year, day.month, day.day, hour, tzinfo=UTC)


CHANGES = {
    "us-spring": at(sunday(2027, 3, 2), 7),  # 2 h à New York, heure d'hiver
    "eu-spring": at(sunday(2027, 3, -1), 1),
    "eu-autumn": at(sunday(2027, 10, -1), 1),
    "us-autumn": at(sunday(2027, 11, 1), 6),  # 2 h à New York, heure d'été
}


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES.keys())
def test_each_change_of_the_year_is_seen_from_both_sides(change: datetime) -> None:
    assert crosses_clock_change(change - HOUR, change + HOUR)
    assert crosses_clock_change(change - SECOND, change)  # à l'échéance, l'heure a déjà changé
    assert not crosses_clock_change(change - HOUR, change - SECOND)
    assert not crosses_clock_change(change, change + HOUR)


def test_the_four_changes_are_four_different_days() -> None:
    assert len({change.date() for change in CHANGES.values()}) == 4


def test_an_interval_without_any_change_crosses_none() -> None:
    assert not crosses_clock_change(datetime(2027, 1, 4, tzinfo=UTC), datetime(2027, 3, 1, tzinfo=UTC))


def test_a_long_interval_with_an_even_number_of_changes_still_crosses_them() -> None:
    """Un an plus tard, l'heure est la même qu'au départ : comparer les deux bouts ne suffit pas."""
    start = datetime(2027, 1, 4, tzinfo=UTC)
    assert crosses_clock_change(start, start + timedelta(days=364))
    assert crosses_clock_change(CHANGES["us-spring"] - HOUR, CHANGES["us-autumn"] + HOUR)


def test_an_empty_or_reversed_interval_crosses_none() -> None:
    change = CHANGES["eu-spring"]
    assert not crosses_clock_change(change, change)
    assert not crosses_clock_change(change + HOUR, change - HOUR)


def test_a_moment_without_a_zone_is_refused() -> None:
    aware = datetime(2027, 1, 4, tzinfo=UTC)
    for start, end in ((aware.replace(tzinfo=None), aware), (aware, aware.replace(tzinfo=None))):
        with pytest.raises(ValueError, match="fuseau"):
            crosses_clock_change(start, end)


def test_without_zone_data_nothing_is_concluded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(clock_changes, "ZONES", ("America/New_York", "Nowhere/Missing"))
    start = datetime(2027, 1, 4, tzinfo=UTC)
    with pytest.raises(ClockRulesMissingError):
        crosses_clock_change(start, start + HOUR)


def test_the_module_only_uses_the_standard_library() -> None:
    tree = ast.parse(inspect.getsource(clock_changes))
    imported = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
    assert imported == {"__future__", "datetime", "typing", "zoneinfo"}
    assert not any(isinstance(node, ast.Import) for node in ast.walk(tree))
