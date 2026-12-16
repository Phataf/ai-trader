"""Bornes des cycles financiers (jalon 1.6, incrément 4 ; ADR 0020).

Les bornes se lisent dans une configuration versionnée (``config/control/cycle_calendar.yaml`` : UTC, lundi, 00:00 par
défaut), jamais dans une constante du code. Un cycle sans date de départ commence au premier jour ouvré à la borne
quotidienne, au plus tôt à la validité du mandat (hypothèse nommée ``H-CYC-FIRST-TRADING-DAY``, liée à H-SYM-01). Le
calendrier des cycles ne ferme rien, ne change aucun risque et ne touche aucune fenêtre d'évaluation : il ne fait que
dater.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from traderia.config.loading import ConfigError
from traderia.core.contracts import FinancialCycle
from traderia.core.contracts.enums import CycleKind
from traderia.cycles import schedule
from traderia.cycles.schedule import (
    CycleCalendar,
    CycleScheduleError,
    cycle_window,
    first_cycle_start,
    load_cycle_calendar,
)

ROOT = Path(__file__).resolve().parents[2]
CONFIG = ROOT / "config" / "control" / "cycle_calendar.yaml"
UTC_CAL = CycleCalendar()
WED = datetime(2026, 12, 9, tzinfo=UTC)  # mercredi
MON = datetime(2026, 12, 7, tzinfo=UTC)


def at(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


def cycle(kind: CycleKind, **over: Any) -> FinancialCycle:
    base: dict[str, Any] = {"kind": kind}
    if kind is CycleKind.CUSTOM:
        base["length_days"] = 10
    base.update(over)
    return FinancialCycle.model_validate(base)


# --- configuration -----------------------------------------------------------------------------------------------


def test_the_versioned_configuration_holds_the_defaults() -> None:
    calendar = load_cycle_calendar(CONFIG)
    assert calendar == CycleCalendar()
    assert (calendar.version, calendar.timezone, calendar.week_starts_on, calendar.day_start_minute) == (
        1,
        "UTC",
        "MONDAY",
        0,
    )


@pytest.mark.parametrize(
    "body",
    [
        "version: 1\ntimezone: Mars/Olympus\n",
        "version: 1\nday_start_minute: 1440\n",
        "version: 1\nweek_starts_on: FUNDAY\n",
        "version: 0\n",
        "version: 1\nunknown: 1\n",
    ],
    ids=["unknown-timezone", "minute-out-of-day", "unknown-weekday", "version-zero", "unknown-key"],
)
def test_an_invalid_configuration_is_refused_at_load(tmp_path: Path, body: str) -> None:
    path = tmp_path / "cycle_calendar.yaml"
    path.write_text(body, encoding="utf-8")
    with pytest.raises(ConfigError):
        load_cycle_calendar(path)


# --- départ du premier cycle ---------------------------------------------------------------------------------------


def test_the_first_trading_day_hypothesis_is_named() -> None:
    assert schedule.FIRST_TRADING_DAY_HYPOTHESIS == "H-CYC-FIRST-TRADING-DAY"


@pytest.mark.parametrize(
    ("valid_from", "expected"),
    [
        (at(2026, 12, 7), at(2026, 12, 7)),  # lundi à la borne : ce jour même
        (at(2026, 12, 9, 10), at(2026, 12, 10)),  # mercredi en cours de journée : jeudi
        (at(2026, 12, 11, 10), at(2026, 12, 14)),  # vendredi en cours de journée : lundi
        (at(2026, 12, 12, 9), at(2026, 12, 14)),  # samedi : lundi
        (at(2026, 12, 13, 23, 59), at(2026, 12, 14)),  # dimanche soir : lundi
    ],
)
def test_without_a_start_the_cycle_begins_on_the_first_trading_day(valid_from: datetime, expected: datetime) -> None:
    assert first_cycle_start(cycle(CycleKind.WEEKLY), valid_from=valid_from, calendar=UTC_CAL) == expected


def test_an_explicit_start_is_kept() -> None:
    explicit = at(2026, 12, 9, 6)
    assert first_cycle_start(cycle(CycleKind.MONTHLY, starts_at=explicit), valid_from=MON, calendar=UTC_CAL) == explicit


def test_an_explicit_start_before_the_mandate_is_refused() -> None:
    with pytest.raises(CycleScheduleError, match="validité"):
        first_cycle_start(cycle(CycleKind.MONTHLY, starts_at=MON - timedelta(days=1)), valid_from=MON, calendar=UTC_CAL)


def test_the_daily_boundary_follows_the_configuration() -> None:
    paris = CycleCalendar(timezone="Europe/Paris", day_start_minute=60)  # 01:00 à Paris = 00:00 UTC en hiver
    assert first_cycle_start(cycle(CycleKind.WEEKLY), valid_from=at(2026, 12, 9, 10), calendar=paris) == at(
        2026, 12, 10
    )


# --- fenêtres ----------------------------------------------------------------------------------------------------


def test_weekly_windows_start_partial_then_follow_the_week() -> None:
    first = cycle_window(cycle(CycleKind.WEEKLY), first_start=WED, at=at(2026, 12, 10, 12), calendar=UTC_CAL)
    assert first is not None
    assert (first.cycle_id, first.index, first.started_at, first.scheduled_end) == (
        "weekly-20261209",
        0,
        WED,
        at(2026, 12, 14),
    )
    nxt = cycle_window(cycle(CycleKind.WEEKLY), first_start=WED, at=at(2026, 12, 15), calendar=UTC_CAL)
    assert nxt is not None
    assert (nxt.cycle_id, nxt.index, nxt.started_at, nxt.scheduled_end) == (
        "weekly-20261214",
        1,
        at(2026, 12, 14),
        at(2026, 12, 21),
    )


def test_monthly_windows_follow_calendar_months() -> None:
    w = cycle_window(cycle(CycleKind.MONTHLY), first_start=WED, at=at(2027, 2, 28, 23), calendar=UTC_CAL)
    assert w is not None
    assert (w.cycle_id, w.index, w.started_at, w.scheduled_end) == (
        "monthly-20270201",
        2,
        at(2027, 2, 1),
        at(2027, 3, 1),
    )


def test_monthly_boundaries_honour_daylight_saving_in_the_configured_zone() -> None:
    paris = CycleCalendar(timezone="Europe/Paris")
    w = cycle_window(cycle(CycleKind.MONTHLY), first_start=WED, at=at(2027, 4, 15), calendar=paris)
    assert w is not None
    assert (w.started_at, w.scheduled_end) == (at(2027, 3, 31, 22), at(2027, 4, 30, 22))  # 00:00 à Paris, heure d'été


def test_custom_windows_last_their_calendar_days() -> None:
    w = cycle_window(cycle(CycleKind.CUSTOM), first_start=WED, at=at(2026, 12, 25), calendar=UTC_CAL)
    assert w is not None
    assert (w.cycle_id, w.index, w.started_at, w.scheduled_end) == (
        "custom-20261219",
        1,
        at(2026, 12, 19),
        at(2026, 12, 29),
    )


def test_a_continuous_cycle_never_ends_on_schedule() -> None:
    w = cycle_window(cycle(CycleKind.CONTINUOUS), first_start=WED, at=at(2030, 1, 1), calendar=UTC_CAL)
    assert w is not None
    assert (w.cycle_id, w.index, w.started_at, w.scheduled_end) == ("continuous-20261209", 0, WED, None)


def test_before_the_first_start_there_is_no_cycle() -> None:
    assert (
        cycle_window(cycle(CycleKind.WEEKLY), first_start=WED, at=WED - timedelta(seconds=1), calendar=UTC_CAL) is None
    )


def test_a_naive_instant_is_refused() -> None:
    with pytest.raises(CycleScheduleError, match="UTC"):
        cycle_window(cycle(CycleKind.WEEKLY), first_start=WED, at=datetime(2026, 12, 10), calendar=UTC_CAL)  # noqa: DTZ001


# --- propriétés : des fenêtres contiguës qui contiennent l'instant ----------------------------------------------------

KINDS = st.sampled_from([CycleKind.WEEKLY, CycleKind.MONTHLY, CycleKind.CUSTOM])
ZONES = st.sampled_from([CycleCalendar(), CycleCalendar(timezone="Europe/Paris", week_starts_on="SUNDAY")])
OFFSETS = st.integers(min_value=0, max_value=3 * 366 * 24 * 3600)


@settings(max_examples=2_000, deadline=None)
@given(kind=KINDS, calendar=ZONES, offset=OFFSETS, length=st.integers(min_value=1, max_value=366))
def test_windows_contain_the_instant_and_tile_time(
    kind: CycleKind, calendar: CycleCalendar, offset: int, length: int
) -> None:
    fc = cycle(kind, length_days=length) if kind is CycleKind.CUSTOM else cycle(kind)
    now = WED + timedelta(seconds=offset)
    w = cycle_window(fc, first_start=WED, at=now, calendar=calendar)
    assert w is not None and w.scheduled_end is not None
    assert w.started_at <= now < w.scheduled_end
    nxt = cycle_window(fc, first_start=WED, at=w.scheduled_end, calendar=calendar)
    assert nxt is not None
    assert nxt.started_at == w.scheduled_end and nxt.index == w.index + 1
    assert nxt.cycle_id != w.cycle_id
    again = cycle_window(fc, first_start=WED, at=w.started_at, calendar=calendar)
    assert again == w  # reconstructible : même fenêtre depuis son propre début
