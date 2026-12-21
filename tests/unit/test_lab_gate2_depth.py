"""Porte 2 : précondition de profondeur des données. La région lue est le bloc contigu d'avant la période déjà vue par
le cadrage (2025-01-01), compté en jours de trading avec le calendrier des sous-périodes ; sous 520 jours, refus. Ce
n'est pas un changement des critères préenregistrés (REFERENCE § 16) : rien n'est relâché. Calendriers fictifs."""

from __future__ import annotations

import inspect
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest

from traderia.cli.lab import read_declarations
from traderia.lab.backtest.gate2 import (
    GATE2_EXPOSED_FROM,
    GATE2_MIN_DEPTH_TRADING_DAYS,
    Gate2Error,
    gate2_depth,
    gate2_region,
    gate2_subperiods,
)
from traderia.lab.validation import TradingCalendar, day_end, day_start

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
CADRAGE = REPO / "research/declarations/cadrage-ftmo.yaml"
LAST_BEFORE = date(2024, 12, 31)  # dernier jour avant la période déjà vue


def weekdays_back(last: date, count: int) -> list[date]:
    """``count`` jours ouvrés, le dernier au plus tard ``last``, dans l'ordre."""
    days: list[date] = []
    day = last
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day -= timedelta(days=1)
    return days[::-1]


def weekdays_from(first: date, count: int) -> list[date]:
    days: list[date] = []
    day = first
    while len(days) < count:
        if day.weekday() < 5:
            days.append(day)
        day += timedelta(days=1)
    return days


def refusal(calendar: TradingCalendar) -> str:
    with pytest.raises(Gate2Error) as caught:
        gate2_region(calendar)
    return str(caught.value)


def test_the_minimum_is_520_trading_days() -> None:
    assert GATE2_MIN_DEPTH_TRADING_DAYS == 520


def test_exactly_520_trading_days_before_the_seen_period_are_accepted() -> None:
    days = weekdays_back(LAST_BEFORE, 520)
    assert gate2_region(TradingCalendar(tuple(days))) == (day_start(days[0]), GATE2_EXPOSED_FROM)


def test_519_trading_days_are_refused_and_never_called_complete() -> None:
    message = refusal(TradingCalendar(tuple(weekdays_back(LAST_BEFORE, 519))))
    assert message == ("profondeur insuffisante pour la porte 2 : 519 jours de trading avant 2025-01-01, 520 au moins")
    assert "jeu complet" not in message


def test_a_dataset_starting_inside_the_seen_period_is_refused() -> None:
    message = refusal(TradingCalendar(tuple(weekdays_from(date(2025, 1, 2), 800))))
    assert message.startswith("profondeur insuffisante pour la porte 2 : 0 jours de trading avant 2025-01-01")
    assert "jeu complet" not in message


def test_a_dataset_ending_before_the_seen_period_ends_the_region_at_its_last_day() -> None:
    days = weekdays_back(date(2024, 6, 28), 600)
    assert gate2_region(TradingCalendar(tuple(days))) == (day_start(days[0]), day_end(days[-1]))


def test_days_inside_or_after_the_seen_period_never_extend_the_region() -> None:
    before = weekdays_back(LAST_BEFORE, 520)
    seen = weekdays_from(date(2025, 1, 2), 360)  # jusqu'à mi-2026 : période déjà vue
    after = weekdays_from(date(2026, 5, 26), 150)  # bloc d'après, jamais ajouté
    calendar = TradingCalendar(tuple(before + seen + after))
    assert gate2_region(calendar) == (day_start(before[0]), GATE2_EXPOSED_FROM)
    assert refusal(TradingCalendar(tuple(before[1:] + seen + after))).startswith(
        "profondeur insuffisante pour la porte 2 : 519 jours de trading"
    )


def test_the_thirds_are_cut_inside_the_region() -> None:
    days = weekdays_back(LAST_BEFORE, 530) + weekdays_from(date(2025, 1, 2), 100)
    calendar = TradingCalendar(tuple(days))
    thirds = gate2_subperiods(calendar, *gate2_region(calendar))
    assert thirds[-1].segment.end == GATE2_EXPOSED_FROM
    assert sum(third.segment.trading_days for third in thirds) == 530


def test_no_caller_can_move_the_seen_period() -> None:
    assert list(inspect.signature(gate2_region).parameters) == ["calendar"]


def test_the_seen_period_is_the_one_declared_by_the_framing_study() -> None:
    """La constante suit la déclaration des expositions du cadrage ; elle ne change que par décision du propriétaire."""
    exposures = read_declarations(CADRAGE, REPO)["exposures"]
    eurusd = [e for e in exposures if any(i["symbol"] == "EURUSD" for i in e["instruments"])]

    def utc(text: str) -> datetime:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).astimezone(UTC)

    assert min(utc(e["start"]) for e in eurusd) == GATE2_EXPOSED_FROM
    assert max(utc(e["end"]) for e in eurusd) == datetime(2026, 5, 25, tzinfo=UTC)


# --- les dimanches ne comptent pas dans la profondeur ----------------------------------------------------------------


def with_sundays(days: list[date]) -> TradingCalendar:
    """Calendrier UTC d'un marché qui ouvre le dimanche soir : chaque lundi est précédé de son dimanche."""
    return TradingCalendar(tuple(sorted(days + [day - timedelta(days=1) for day in days if day.weekday() == 0])))


def test_520_dates_that_count_the_sundays_are_refused() -> None:
    """Une ouverture du dimanche soir appartient à la séance du lundi : 520 dates UTC n'y font qu'environ 20 mois."""
    dates = with_sundays(weekdays_back(LAST_BEFORE, 520)).days[-520:]
    assert len(dates) == 520 and sum(day.weekday() == 6 for day in dates) > 80
    kept = sum(day.weekday() < 5 for day in dates)
    assert refusal(TradingCalendar(dates)) == (
        f"profondeur insuffisante pour la porte 2 : {kept} jours de trading avant 2025-01-01, 520 au moins"
    )


def test_519_weekdays_and_all_their_sundays_are_refused() -> None:
    calendar = with_sundays(weekdays_back(LAST_BEFORE, 519))
    assert len(calendar.days) > 520
    assert "519 jours de trading" in refusal(calendar)


def test_520_weekdays_are_accepted_with_their_sundays_inside_unchanged_bounds() -> None:
    """Le premier jour lu reste le premier jour du calendrier, un dimanche compris : seul le décompte change."""
    days = weekdays_back(LAST_BEFORE, 520)
    while days[0].weekday() != 0:
        days = weekdays_back(LAST_BEFORE, len(days) + 1)
    calendar = with_sundays(days)
    assert calendar.days[0].weekday() == 6
    assert gate2_region(calendar) == (day_start(calendar.days[0]), GATE2_EXPOSED_FROM)
    exact = with_sundays(weekdays_back(LAST_BEFORE, 520))
    assert gate2_region(exact) == (day_start(exact.days[0]), GATE2_EXPOSED_FROM)


def test_the_thirds_still_share_every_day_of_the_calendar() -> None:
    calendar = with_sundays(weekdays_back(LAST_BEFORE, 530))
    region = gate2_region(calendar)
    thirds = gate2_subperiods(calendar, *region)
    assert sum(third.segment.trading_days for third in thirds) == len(calendar.within(*region)) > 530


def test_the_depth_counts_whole_weekdays_of_the_region_only() -> None:
    calendar = TradingCalendar(tuple(date(2024, 1, 5) + timedelta(days=i) for i in range(5)))  # vendredi à mardi
    start, end = day_start(date(2024, 1, 5)), day_end(date(2024, 1, 9))
    assert gate2_depth(calendar, start, end) == 3
    assert gate2_depth(calendar, start + timedelta(hours=1), end) == 2
    assert gate2_depth(calendar, day_start(date(2024, 1, 6)), day_end(date(2024, 1, 7))) == 0
