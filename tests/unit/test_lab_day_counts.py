"""Comptes de jours du contrôle à blanc de l'import HISTO-XM : jours que compte la porte 2 (UTC), journées à l'heure
du serveur, journées sans barre ou incomplètes. Des nombres seulement ; barres fabriquées."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.unit.test_cli_lab_import_histo_xm import arguments, licence_file
from tests.unit.test_lab_histo_xm_import import server_lines, write_histo
from traderia.cli.app import app
from traderia.cli.lab_day_counts import report_lines
from traderia.lab.backtest.day_counts import DayCounts, count_days

M15 = timedelta(minutes=15)
WINTER = timedelta(hours=2)  # heure du serveur moins UTC, en hiver


def _server(text: str) -> datetime:
    """Heure du serveur, sans fuseau."""
    return datetime.fromisoformat(text)


def _day(day: str, bars: int) -> list[datetime]:
    """``bars`` barres M15 fabriquées à partir de minuit, heure du serveur."""
    start = _server(f"{day}T00:00:00")
    return [start + M15 * index for index in range(bars)]


def _count(times: list[datetime]) -> DayCounts:
    return count_days([(moment - WINTER).replace(tzinfo=UTC) for moment in times], times, M15)


def test_a_full_week_and_the_three_shortfalls() -> None:
    week = [
        *_day("2024-12-02", 96),
        *_day("2024-12-03", 96),
        *_day("2024-12-04", 91),  # manque 1 h 15
        *_day("2024-12-05", 79),  # manque 4 h 15
        *_day("2024-12-06", 65),  # manque 7 h 45
    ]
    found = _count(week)
    assert (found.server_days, found.full_day_bars, found.full_days) == (5, 96, 2)
    assert (found.missing_over_1h, found.missing_over_4h, found.missing_over_7h30) == (3, 2, 1)


def test_a_shortfall_equal_to_a_threshold_is_not_counted() -> None:
    week = [
        *_day("2024-12-02", 96),
        *_day("2024-12-03", 96),
        *_day("2024-12-04", 92),  # manque 1 h juste
        *_day("2024-12-05", 80),  # manque 4 h juste
        *_day("2024-12-06", 66),  # manque 7 h 30 juste
    ]
    found = _count(week)
    assert (found.missing_over_1h, found.missing_over_4h, found.missing_over_7h30) == (2, 1, 0)


def test_the_most_frequent_count_is_the_full_day_and_a_tie_takes_the_longer_one() -> None:
    found = _count([*_day("2024-12-02", 92), *_day("2024-12-03", 96), *_day("2024-12-04", 96)])
    assert (found.full_day_bars, found.full_days, found.missing_over_1h) == (96, 2, 0)
    tie = _count([*_day("2024-12-02", 80), *_day("2024-12-03", 96)])
    assert (tie.full_day_bars, tie.full_days, tie.missing_over_1h) == (96, 1, 1)


def test_weekdays_without_any_bar_are_counted_up_to_the_end_of_2024() -> None:
    # Jeudi 2024-12-26, rien le 27, lundi 30 présent, mardi 31 absent.
    found = _count([*_day("2024-12-26", 96), *_day("2024-12-30", 96)])
    assert (found.server_days, found.empty_server_days) == (2, 2)


def test_weekend_bars_enter_no_count_of_server_days() -> None:
    found = _count([*_day("2024-12-27", 96), *_day("2024-12-28", 4), *_day("2024-12-29", 4)])
    assert (found.server_days, found.full_days, found.missing_over_1h, found.empty_server_days) == (1, 1, 0, 2)


def test_the_server_limit_follows_the_server_date_and_the_gate_follows_utc() -> None:
    # Huit barres du 2025-01-01 à l'heure du serveur : en UTC, elles tombent le 2024-12-31.
    late = [_server("2025-01-01T00:00:00") + M15 * index for index in range(8)]
    found = _count([*_day("2024-12-30", 96), *late])
    assert (found.server_days, found.missing_over_1h) == (1, 0)
    assert found.gate_days == 2  # 30 et 31 décembre en UTC ; le dimanche 29 ne compte pas


def test_the_gate_count_leaves_out_the_sunday_hours_and_2025() -> None:
    # Lundi à l'heure du serveur : ses deux premières heures sont un dimanche en UTC.
    found = _count([*_day("2024-12-02", 96), *_day("2025-01-06", 96)])
    assert found.gate_days == 1


def test_a_set_that_starts_after_2024_counts_nothing() -> None:
    found = _count(_day("2025-01-06", 96))
    assert found == DayCounts(0, 0, 0, 0, 0, 0, 0, 0)
    assert "aucune journée" in "\n".join(report_lines(found))


def test_the_report_states_numbers_and_the_required_depth() -> None:
    lines = report_lines(DayCounts(536, 533, 3, 92, 500, 30, 12, 4))
    assert lines == (
        "Porte 2 (avant le 2025-01-01, en UTC selon la convention horaire déclarée) : 536 jours de trading, du "
        "lundi au vendredi ; 520 exigés.",
        "Journées du serveur : date de l'horloge du serveur telle qu'écrite dans l'export, début à 0 h supposé, non "
        "mesuré.",
        "Du lundi au vendredi, avant le 2025-01-01 : 533 journées avec au moins une barre, 3 sans aucune.",
        "Journée pleine : 92 barres, le nombre le plus fréquent (500 journées).",
        "Il manque plus de 1 h à 30 journées, plus de 4 h à 12, plus de 7 h 30 à 4.",
    )


@pytest.mark.parametrize("extra", [["--dry-run"], []], ids=["dry-run", "import"])
def test_the_command_prints_the_counts(tmp_path: Path, extra: list[str]) -> None:
    licence_file(tmp_path)
    write_histo(tmp_path / "histo", server_lines(_server("2024-12-02T00:00:00"), 96 * 3))
    result = CliRunner().invoke(app, [*arguments(tmp_path), *extra])
    assert result.exit_code == 0, result.output
    assert "convention horaire déclarée) : 3 jours de trading" in result.output
    assert "début à 0 h supposé, non mesuré." in result.output
    assert "3 journées avec au moins une barre, 19 sans aucune." in result.output
    assert "Journée pleine : 96 barres, le nombre le plus fréquent (3 journées)." in result.output
    assert "plus de 1 h à 0 journées, plus de 4 h à 0, plus de 7 h 30 à 0." in result.output
