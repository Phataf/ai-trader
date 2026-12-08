"""Fenêtres chronologiques de la validation (jalon 2.4, incrément 1) : jours de trading, embargo, walk-forward ancré
et glissant, purge, sous-périodes, refus du segment scellé."""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from traderia.core.contracts.lab import ChronologicalSplit, SealedSegment
from traderia.lab.validation import (
    SealedSegmentOverlapError,
    Segment,
    TradingCalendar,
    ValidationRuleError,
    WalkForwardScheme,
    day_end,
    day_start,
    declared_subperiods,
    purge,
    split_segments,
    walk_forward,
    walk_forward_for_split,
    yearly_subperiods,
)


def weekdays(first: date, count: int) -> tuple[date, ...]:
    days: list[date] = []
    current = first
    while len(days) < count:
        if current.weekday() < 5:
            days.append(current)
        current += timedelta(days=1)
    return tuple(days)


MONDAY = date(2024, 1, 1)
DAYS = weekdays(MONDAY, 300)
CALENDAR = TradingCalendar(DAYS)
START = day_start(DAYS[0])
END = day_start(DAYS[-1]) + timedelta(days=1)


def at(day: date, hour: int = 0) -> datetime:
    return day_start(day) + timedelta(hours=hour)


def count_between(first: datetime, last: datetime) -> int:
    """Jours de trading du calendrier dans ``[first, last)``."""
    return sum(1 for day in DAYS if first <= day_start(day) < last)


@dataclass(frozen=True)
class Trade:
    opened_at: datetime
    closed_at: datetime


# --- Calendrier --------------------------------------------------------------------------------------------------


def test_the_calendar_counts_the_days_the_data_shows() -> None:
    stamps = [at(DAYS[2], 9), at(DAYS[0], 23), at(DAYS[0], 1), at(DAYS[2], 10)]
    assert TradingCalendar.from_timestamps(stamps).days == (DAYS[0], DAYS[2])


def test_a_timestamp_without_a_time_zone_is_refused() -> None:
    with pytest.raises(ValidationRuleError, match="fuseau"):
        TradingCalendar.from_timestamps([datetime(2024, 1, 1, 9)])  # noqa: DTZ001 - le refus est l'objet du test


def test_an_empty_or_unsorted_calendar_is_refused() -> None:
    with pytest.raises(ValidationRuleError, match="vide"):
        TradingCalendar(())
    with pytest.raises(ValidationRuleError, match="triés"):
        TradingCalendar((DAYS[1], DAYS[0]))
    with pytest.raises(ValidationRuleError, match="triés"):
        TradingCalendar((DAYS[0], DAYS[0]))


def test_a_day_cut_by_a_region_bound_is_never_read() -> None:
    assert CALENDAR.within(at(DAYS[0], 12), at(DAYS[3], 12)) == (DAYS[1], DAYS[2])
    assert CALENDAR.within(at(DAYS[0]), at(DAYS[3])) == (DAYS[0], DAYS[1], DAYS[2])


def test_instants_in_another_time_zone_are_read_in_utc() -> None:
    paris = at(DAYS[1]).astimezone(ZoneInfo("Europe/Paris"))
    assert CALENDAR.within(paris, at(DAYS[3])) == (DAYS[1], DAYS[2])


# --- Séparation préenregistrée et embargo ------------------------------------------------------------------------


def split(embargo: int, *, with_validation: bool = True) -> ChronologicalSplit:
    return ChronologicalSplit(
        holdout_id="sim-holdout",
        holdout_symbols=("EURUSD",),
        start=at(DAYS[0]),
        train_end=at(DAYS[150]),
        validation_end=at(DAYS[220]) if with_validation else at(DAYS[150]),
        end=END,
        embargo_trading_days=embargo,
    )


def test_the_embargo_removes_the_last_trading_days_of_each_segment_followed_by_another() -> None:
    segments = split_segments(split(5), CALENDAR)
    assert segments.train.trading_days == 150 - 5
    assert segments.train.end == day_end(DAYS[144])
    assert segments.validation is not None
    assert segments.validation.start == at(DAYS[150])
    assert segments.validation.trading_days == 70 - 5
    assert segments.validation.end == day_end(DAYS[214])
    assert segments.sealed.start == at(DAYS[220])
    assert segments.sealed.trading_days == 80  # le segment scellé reste tel que déclaré


def test_without_validation_the_training_is_separated_from_the_sealed_segment() -> None:
    segments = split_segments(split(3, with_validation=False), CALENDAR)
    assert segments.validation is None
    assert segments.train.trading_days == 147
    assert count_between(segments.train.end, segments.sealed.start) == 3


def test_the_embargo_counts_trading_days_not_calendar_days() -> None:
    friday = DAYS[4]
    assert friday.weekday() == 4
    data = ChronologicalSplit(
        holdout_id="sim-holdout",
        holdout_symbols=("EURUSD",),
        start=at(DAYS[0]),
        train_end=at(DAYS[7]),  # mercredi de la deuxième semaine
        validation_end=at(DAYS[7]),
        end=at(DAYS[20]),
        embargo_trading_days=2,
    )
    segments = split_segments(data, CALENDAR)
    assert segments.train.end == day_end(friday)  # lundi et mardi forment l'embargo, le week-end ne compte pas
    assert (data.train_end - segments.train.end).days == 4
    assert count_between(segments.train.end, data.train_end) == 2


def test_an_embargo_longer_than_a_segment_is_refused() -> None:
    data = ChronologicalSplit(
        holdout_id="sim-holdout",
        holdout_symbols=("EURUSD",),
        start=at(DAYS[0]),
        train_end=at(DAYS[3]),
        validation_end=at(DAYS[3]),
        end=at(DAYS[10]),
        embargo_trading_days=3,
    )
    with pytest.raises(ValidationRuleError, match="embargo"):
        split_segments(data, CALENDAR)


def test_a_sealed_segment_without_a_whole_trading_day_is_refused() -> None:
    saturday = MONDAY + timedelta(days=5)
    data = ChronologicalSplit(
        holdout_id="sim-holdout",
        holdout_symbols=("EURUSD",),
        start=at(DAYS[0]),
        train_end=day_start(saturday),
        validation_end=day_start(saturday),
        end=day_start(saturday) + timedelta(days=2),
    )
    with pytest.raises(ValidationRuleError, match="scellé"):
        split_segments(data, CALENDAR)


# --- Walk-forward ------------------------------------------------------------------------------------------------


def test_anchored_windows_grow_from_the_start_and_test_blocks_follow_one_another() -> None:
    scheme = WalkForwardScheme(mode="ANCHORED", train_trading_days=100, test_trading_days=20, embargo_trading_days=2)
    windows = walk_forward(CALENDAR, START, END, scheme)
    assert len(windows) == (300 - 102) // 20
    for window in windows:
        assert window.train.start == START
        assert count_between(window.train.end, window.test.start) == 2
        assert window.test.trading_days == 20
    assert [w.train.trading_days for w in windows[:3]] == [100, 120, 140]
    for earlier, later in itertools.pairwise(windows):
        assert earlier.test.end == later.test.start
    assert [w.index for w in windows] == list(range(len(windows)))


def test_rolling_windows_keep_a_fixed_training_length() -> None:
    scheme = WalkForwardScheme(mode="ROLLING", train_trading_days=60, test_trading_days=20, embargo_trading_days=1)
    windows = walk_forward(CALENDAR, START, END, scheme)
    assert {w.train.trading_days for w in windows} == {60}
    assert windows[1].train.start > windows[0].train.start
    assert all(count_between(w.train.end, w.test.start) == 1 for w in windows)


@pytest.mark.parametrize("mode", ["ANCHORED", "ROLLING"])
@pytest.mark.parametrize(("train", "test", "step", "embargo"), [(5, 1, None, 0), (40, 15, 25, 3), (120, 60, 60, 10)])
def test_windows_are_ordered_disjoint_and_inside_the_region(
    mode: str, train: int, test: int, step: int | None, embargo: int
) -> None:
    scheme = WalkForwardScheme(
        mode=mode,  # type: ignore[arg-type]
        train_trading_days=train,
        test_trading_days=test,
        step_trading_days=step,
        embargo_trading_days=embargo,
    )
    region_start, region_end = at(DAYS[10], 6), at(DAYS[250])
    windows = walk_forward(CALENDAR, region_start, region_end, scheme)
    for window in windows:
        assert region_start <= window.train.start < window.train.end <= window.test.start
        assert window.test.end <= region_end
        assert count_between(window.train.end, window.test.start) == embargo
    for earlier, later in itertools.pairwise(windows):
        assert earlier.test.end <= later.test.start


def test_overlapping_test_windows_are_refused() -> None:
    with pytest.raises(ValidationRuleError, match="chevauchantes"):
        WalkForwardScheme(mode="ROLLING", train_trading_days=50, test_trading_days=20, step_trading_days=10)


@pytest.mark.parametrize(
    "changes",
    [
        {"train_trading_days": 0},
        {"test_trading_days": 0},
        {"embargo_trading_days": -1},
        {"embargo_trading_days": 61},
        {"mode": "EXPANDING"},
    ],
)
def test_malformed_schemes_are_refused(changes: dict[str, object]) -> None:
    base: dict[str, object] = {"mode": "ROLLING", "train_trading_days": 50, "test_trading_days": 20}
    with pytest.raises(ValidationRuleError):
        WalkForwardScheme(**{**base, **changes})  # type: ignore[arg-type]


def test_a_region_too_short_for_one_window_is_refused() -> None:
    scheme = WalkForwardScheme(mode="ANCHORED", train_trading_days=280, test_trading_days=20, embargo_trading_days=1)
    with pytest.raises(ValidationRuleError, match="trop peu"):
        walk_forward(CALENDAR, START, END, scheme)


def sealed_segment(first: datetime, last: datetime) -> SealedSegment:
    return SealedSegment(
        holdout_id="sim-holdout",
        dataset_ids=("sim-eurusd",),
        price_sources=("sim-generator",),
        symbols=("EURUSD",),
        start=first,
        end=last,
    )


def test_a_region_touching_the_sealed_period_is_refused_whatever_its_content() -> None:
    scheme = WalkForwardScheme(mode="ANCHORED", train_trading_days=50, test_trading_days=20)
    sealed = sealed_segment(at(DAYS[200]), END)
    with pytest.raises(SealedSegmentOverlapError):
        walk_forward(CALENDAR, START, at(DAYS[201]), scheme, sealed=sealed)
    assert walk_forward(CALENDAR, START, at(DAYS[200]), scheme, sealed=sealed)


def test_the_walk_forward_of_a_split_stops_one_embargo_before_the_sealed_segment() -> None:
    data = split(4)
    sealed = sealed_segment(data.validation_end, data.end)
    scheme = WalkForwardScheme(mode="ANCHORED", train_trading_days=100, test_trading_days=20, embargo_trading_days=2)
    windows = walk_forward_for_split(data, CALENDAR, scheme, sealed)
    assert windows[-1].test.end <= at(DAYS[216])
    assert count_between(windows[-1].test.end, sealed.start) >= 4
    with pytest.raises(ValidationRuleError, match="différent"):
        walk_forward_for_split(data, CALENDAR, scheme, sealed_segment(at(DAYS[219]), data.end))


# --- Purge -------------------------------------------------------------------------------------------------------


def test_purge_keeps_only_holdings_entirely_inside_the_segment() -> None:
    segment = Segment(start=at(DAYS[10]), end=at(DAYS[20]), trading_days=10)
    inside = Trade(at(DAYS[10]), at(DAYS[19], 23))
    crosses_end = Trade(at(DAYS[19], 20), at(DAYS[20], 1))
    closes_on_the_end = Trade(at(DAYS[19], 20), at(DAYS[20]))
    crosses_start = Trade(at(DAYS[9], 22), at(DAYS[10], 2))
    outside = Trade(at(DAYS[25]), at(DAYS[26]))
    result = purge([inside, crosses_end, closes_on_the_end, crosses_start, outside], segment)
    assert result.kept == (inside,)
    assert result.purged == (crosses_end, closes_on_the_end, crosses_start)


def test_purge_refuses_a_holding_closed_before_it_opened() -> None:
    segment = Segment(start=at(DAYS[10]), end=at(DAYS[20]), trading_days=10)
    with pytest.raises(ValidationRuleError, match="avant son ouverture"):
        purge([Trade(at(DAYS[12]), at(DAYS[11]))], segment)


# --- Sous-périodes -----------------------------------------------------------------------------------------------


def test_yearly_subperiods_split_the_region_by_utc_year() -> None:
    periods = yearly_subperiods(CALENDAR, START, END)
    assert [p.label for p in periods] == ["2024", "2025"]
    assert periods[0].segment.end == datetime(2025, 1, 1, tzinfo=UTC)
    assert sum(p.segment.trading_days for p in periods) == 300


def test_declared_subperiods_are_named_disjoint_and_inside_the_region() -> None:
    calm = ("calm", at(DAYS[0]), at(DAYS[100]))
    stress = ("stress", at(DAYS[100]), at(DAYS[150]))
    periods = declared_subperiods(CALENDAR, [stress, calm], START, END)
    assert [(p.label, p.segment.trading_days) for p in periods] == [("calm", 100), ("stress", 50)]
    with pytest.raises(ValidationRuleError, match="chevauchante"):
        declared_subperiods(CALENDAR, [calm, ("stress", at(DAYS[99]), at(DAYS[150]))], START, END)
    with pytest.raises(ValidationRuleError, match="hors"):
        declared_subperiods(CALENDAR, [("late", at(DAYS[290]), END + timedelta(days=3))], START, END)
    with pytest.raises(ValidationRuleError, match="uniques"):
        declared_subperiods(CALENDAR, [calm, ("calm", at(DAYS[100]), at(DAYS[150]))], START, END)
    with pytest.raises(ValidationRuleError, match="au moins une"):
        declared_subperiods(CALENDAR, [], START, END)
