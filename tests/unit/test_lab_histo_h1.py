"""Règle H1 de la garde de l'importeur HISTO-XM (preuve 1) : la base « New York + 7 h » n'est retenue que si les barres
M15 du jeu, lues à l'heure du serveur, la prouvent. Semaines d'écart (les États-Unis ont changé d'heure, l'Europe pas
encore), zéro barre le dimanche et ouverture du lundi entre 00:00 et 00:59 (K2), plancher de quatre semaines
concordantes dont une d'automne et deux par année entièrement couverte (K3), dates calculées par la règle (K4),
semaine partielle en bord de jeu, fenêtre d'exclusion des mesures (K1). Les heures sont générées : une session de
marché fixe (du dimanche 17:00 au vendredi 17:00 à New York), convertie dans le fuseau de chaque serveur candidat."""

from __future__ import annotations

import inspect
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import get_type_hints
from zoneinfo import ZoneInfo

import pytest

from traderia.lab.data import TimeBasis
from traderia.lab.data.external.h1 import (
    H1_RULE_VERSION,
    GapWeek,
    count_faults,
    eu_switches,
    expected_offset_seconds,
    gap_weeks,
    measurement_excluded,
    prove,
    read_server_times,
    us_switches,
)

NEW_YORK = ZoneInfo("America/New_York")
ATHENS = ZoneInfo("Europe/Athens")
STEP = timedelta(minutes=15)
PREFIX = f"Base horaire prouvée (H1, preuve 1, règle {H1_RULE_VERSION}) : "

SERVERS: dict[str, Callable[[datetime], datetime]] = {
    "new_york_plus_7": lambda t: t.astimezone(NEW_YORK).replace(tzinfo=None) + timedelta(hours=7),
    "eastern_europe": lambda t: t.astimezone(ATHENS).replace(tzinfo=None),
    "fixed_utc_plus_2": lambda t: t.replace(tzinfo=None) + timedelta(hours=2),
}


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


def at(year: int, month: int, day: int, hour: int = 0) -> datetime:
    """Heure du serveur, sans fuseau : c'est ce que porte le CSV du collecteur."""
    return datetime(year, month, day, hour)  # noqa: DTZ001 - heure du serveur, sans fuseau


def server_times(server: str, start: datetime, end: datetime) -> list[datetime]:
    """Ouvertures des barres M15 d'une session de marché fixe, de ``start`` inclus à ``end`` exclu (UTC), à l'heure du
    serveur candidat."""
    convert, times, moment = SERVERS[server], [], start
    while moment < end:
        local = moment.astimezone(NEW_YORK)
        closed = (
            (local.weekday() == 4 and local.hour >= 17)
            or local.weekday() == 5
            or (local.weekday() == 6 and local.hour < 17)
        )
        if not closed:
            times.append(convert(moment))
        moment += STEP
    return times


def without(times: list[datetime], start: datetime, end: datetime) -> list[datetime]:
    """Retire les barres de ``start`` inclus à ``end`` exclu, heures du serveur."""
    return [t for t in times if not start <= t < end]


# 2024 entier ou presque : du lundi 26/02 00:00 au vendredi 08/11 23:45, heure du serveur New York + 7.
YEAR_2024 = (utc(2024, 2, 25, 22), utc(2024, 11, 8, 22))


def test_switch_dates_follow_the_rule_2022_to_2027() -> None:
    expected = {
        2022: ((date(2022, 3, 13), date(2022, 11, 6)), (date(2022, 3, 27), date(2022, 10, 30))),
        2023: ((date(2023, 3, 12), date(2023, 11, 5)), (date(2023, 3, 26), date(2023, 10, 29))),
        2024: ((date(2024, 3, 10), date(2024, 11, 3)), (date(2024, 3, 31), date(2024, 10, 27))),
        2025: ((date(2025, 3, 9), date(2025, 11, 2)), (date(2025, 3, 30), date(2025, 10, 26))),
        2026: ((date(2026, 3, 8), date(2026, 11, 1)), (date(2026, 3, 29), date(2026, 10, 25))),
        2027: ((date(2027, 3, 14), date(2027, 11, 7)), (date(2027, 3, 28), date(2027, 10, 31))),
    }
    for year, (us, eu) in expected.items():
        assert us_switches(year) == us
        assert eu_switches(year) == eu


@pytest.mark.parametrize(
    ("year", "sundays"),
    [
        (2024, [(date(2024, 3, 10), "SPRING"), (date(2024, 3, 17), "SPRING"), (date(2024, 3, 24), "SPRING"),
                (date(2024, 10, 27), "AUTUMN")]),
        (2025, [(date(2025, 3, 9), "SPRING"), (date(2025, 3, 16), "SPRING"), (date(2025, 3, 23), "SPRING"),
                (date(2025, 10, 26), "AUTUMN")]),
        (2026, [(date(2026, 3, 8), "SPRING"), (date(2026, 3, 15), "SPRING"), (date(2026, 3, 22), "SPRING"),
                (date(2026, 10, 25), "AUTUMN")]),
        (2027, [(date(2027, 3, 14), "SPRING"), (date(2027, 3, 21), "SPRING"), (date(2027, 10, 31), "AUTUMN")]),
    ],
)  # fmt: skip
def test_gap_weeks_by_year(year: int, sundays: list[tuple[date, str]]) -> None:
    assert [(week.sunday, week.season) for week in gap_weeks(year)] == sundays


def test_expected_offset_of_the_declared_basis() -> None:
    new_york = TimeBasis("SERVER_NY_OFFSET", 7)
    assert expected_offset_seconds(new_york, utc(2026, 12, 21, 10)) == 7200
    assert expected_offset_seconds(new_york, utc(2026, 7, 15, 10)) == 10800
    assert expected_offset_seconds(new_york, utc(2027, 3, 18, 10)) == 10800  # semaine d'écart : preuve 2, plus tard
    assert expected_offset_seconds(TimeBasis("UTC"), utc(2026, 12, 21, 10)) == 0


@pytest.mark.parametrize(
    ("day", "excluded"),
    [
        (date(2026, 10, 23), True),  # vendredi avant la bascule européenne du 25/10
        (date(2026, 10, 26), True),
        (date(2026, 10, 28), False),  # entre les deux bascules d'automne, hors des fenêtres
        (date(2026, 10, 30), True),  # vendredi avant la bascule américaine du 01/11
        (date(2026, 11, 2), True),
        (date(2026, 12, 21), False),
        (date(2027, 3, 12), True),
        (date(2027, 3, 15), True),
        (date(2027, 3, 16), False),  # fenêtre admise de la preuve 2
        (date(2027, 3, 25), False),
        (date(2027, 3, 26), True),
        (date(2027, 3, 29), True),
    ],
)
def test_measurements_inside_an_exclusion_window_are_refused(day: date, excluded: bool) -> None:
    assert measurement_excluded(datetime(day.year, day.month, day.day, 10, tzinfo=UTC)) is excluded


@pytest.mark.parametrize(
    ("moment", "excluded"),
    [
        (datetime(2026, 10, 22, 23, 59, 59, tzinfo=UTC), False),  # jeudi : admis jusqu'à la dernière seconde
        (datetime(2026, 10, 23, 0, 0, 0, tzinfo=UTC), True),  # vendredi 00:00:00Z : refusé
        (datetime(2026, 10, 26, 23, 59, 59, tzinfo=UTC), True),  # lundi : refusé jusqu'à la dernière seconde
        (datetime(2026, 10, 27, 0, 0, 0, tzinfo=UTC), False),  # mardi 00:00:00Z : admis
        (datetime(2026, 10, 23, 1, 0, 0, tzinfo=ZoneInfo("Europe/Athens")), False),  # jeudi 22:00:00Z
    ],
)
def test_the_exclusion_window_bounds_are_read_in_utc(moment: datetime, excluded: bool) -> None:
    """K1 : les jours de la fenêtre se lisent en UTC, l'heure de ``server_offset_measured_at``."""
    assert measurement_excluded(moment) is excluded


def test_a_new_york_plus_seven_server_is_proved() -> None:
    result = prove(server_times("new_york_plus_7", *YEAR_2024))
    assert result.proved and result.faults == ()
    assert [week.sunday for week in result.concordant] == [
        date(2024, 3, 10),
        date(2024, 3, 17),
        date(2024, 3, 24),
        date(2024, 10, 27),
    ]
    sentence = result.sentence(offset_seconds=7200, measured_at="2026-12-21T10:00:00Z")
    assert sentence.startswith(PREFIX)
    for text in ("2024-03-10", "2024-03-17", "2024-03-24", "2024-10-27", "7200", str(result.open_checked_weeks)):
        assert text in sentence
    assert result.open_checked_weeks > 30


@pytest.mark.parametrize("server", ["eastern_europe", "fixed_utc_plus_2"])
def test_the_other_candidate_servers_are_refused(server: str) -> None:
    result = prove(server_times(server, *YEAR_2024))
    assert not result.proved
    assert result.faults[0].week == date(2024, 3, 10)  # barres le dimanche soir dès la première semaine d'écart
    assert "dimanche" in result.faults[0].reason


def test_a_gap_week_opening_late_is_a_fault() -> None:
    """K2 : zéro barre le dimanche ne suffit pas ; la semaine d'écart doit ouvrir le lundi avant 01:00."""
    times = without(server_times("new_york_plus_7", *YEAR_2024), at(2024, 3, 18), at(2024, 3, 18, 1))
    result = prove(times)
    assert not result.proved
    assert result.faults[0].week == date(2024, 3, 17)
    assert date(2024, 3, 17) not in [week.sunday for week in result.concordant]


@pytest.mark.parametrize(
    ("hole", "week"),
    [
        ((at(2024, 4, 8), at(2024, 4, 8, 2)), date(2024, 4, 7)),  # trou en début de semaine
        ((at(2024, 5, 5), at(2024, 5, 12)), date(2024, 5, 5)),  # semaine entière sans barre
    ],
)
def test_a_data_hole_at_a_week_start_is_a_fault(hole: tuple[datetime, datetime], week: date) -> None:
    result = prove(without(server_times("new_york_plus_7", *YEAR_2024), *hole))
    assert not result.proved
    assert result.faults[0].week == week


def test_christmas_and_new_year_weeks_are_not_open_checked() -> None:
    times = server_times("new_york_plus_7", utc(2023, 12, 10, 22), YEAR_2024[1])
    times = without(times, at(2023, 12, 25), at(2023, 12, 25, 1))  # semaine du 25/12
    times = without(times, at(2024, 1, 1), at(2024, 1, 1, 1))  # semaine du 1/1
    assert prove(times).proved
    refused = prove(without(times, at(2024, 1, 8), at(2024, 1, 8, 1)))  # semaine ordinaire suivante
    assert not refused.proved and refused.faults[0].week == date(2024, 1, 7)


def test_the_floor_needs_four_concordant_weeks() -> None:
    """Un jeu qui ne couvre que le printemps 2025 a trois semaines concordantes : non prouvé."""
    result = prove(server_times("new_york_plus_7", utc(2025, 1, 5, 22), utc(2025, 4, 11, 21)))
    assert len(result.concordant) == 3
    assert not result.proved
    assert any(fault.reason == "semaines d'écart concordantes : 3 (4 exigées)" for fault in result.faults)


def test_floor_and_autumn_counts() -> None:
    """K3 sur des listes : un jeu réel ne peut pas avoir quatre semaines concordantes sans automne (il faudrait deux
    printemps), d'où ce test direct du compte."""
    spring_2024 = [GapWeek(date(2024, 3, day), "SPRING") for day in (10, 17, 24)]
    spring_2025 = [GapWeek(date(2025, 3, day), "SPRING") for day in (9, 16, 23)]
    autumn_2024 = GapWeek(date(2024, 10, 27), "AUTUMN")
    assert count_faults([*spring_2024, autumn_2024], complete_years={2024}) == []
    no_autumn = count_faults([*spring_2024, *spring_2025], complete_years=set())
    assert [fault.reason for fault in no_autumn] == ["aucune semaine d'écart concordante d'automne"]
    too_few = count_faults([*spring_2024[:2], autumn_2024], complete_years=set())
    assert [fault.reason for fault in too_few] == ["semaines d'écart concordantes : 3 (4 exigées)"]
    per_year = count_faults([spring_2024[0], *spring_2025, GapWeek(date(2025, 10, 26), "AUTUMN")], {2024})
    assert [fault.reason for fault in per_year] == ["semaines d'écart concordantes en 2024 : 1 (2 exigées)"]


def test_a_partial_gap_week_at_the_start_changes_nothing() -> None:
    """Texte 8edbaff2 : un jeu qui commence en milieu de semaine d'écart rend le même verdict qu'un jeu sans elle."""
    end = utc(2025, 4, 11, 21)
    started_inside = prove(server_times("new_york_plus_7", utc(2024, 3, 13), end))  # mercredi de la semaine du 10/03
    started_after = prove(server_times("new_york_plus_7", utc(2024, 3, 17, 21), end))  # lundi 18/03 00:00
    assert started_inside.proved and started_after.proved
    assert started_inside.concordant == started_after.concordant
    assert date(2024, 3, 10) not in [week.sunday for week in started_inside.concordant]


def test_a_partial_gap_week_at_the_end_changes_nothing() -> None:
    start = utc(2023, 10, 1, 21)
    ended_inside = prove(server_times("new_york_plus_7", start, utc(2024, 10, 30, 12)))  # mercredi, semaine du 27/10
    ended_before = prove(server_times("new_york_plus_7", start, utc(2024, 10, 25, 21)))  # vendredi 25/10 23:45
    assert ended_inside.proved and ended_before.proved
    assert ended_inside.concordant == ended_before.concordant
    assert len(ended_inside.concordant) == 4  # 29/10/2023 et les trois semaines du printemps 2024


def test_a_sunday_bar_in_a_partial_gap_week_is_a_fault() -> None:
    times = server_times("new_york_plus_7", utc(2023, 10, 1, 21), utc(2024, 10, 30, 12))
    result = prove([*times, at(2024, 10, 27, 23)])
    assert not result.proved
    assert result.faults[0].week == date(2024, 10, 27)
    assert "dimanche" in result.faults[0].reason


def test_the_friday_close_hypothesis() -> None:
    """H-IMPORT-04 : la semaine de la dernière barre n'est complète que si cette barre est celle du vendredi 23:45,
    heure du serveur. Une erreur sur l'hypothèse retire une semaine de la preuve ; elle n'en forge jamais une."""
    start = utc(2023, 10, 1, 21)
    closed = prove(server_times("new_york_plus_7", start, utc(2024, 11, 1, 21)))  # dernière barre vendredi 23:45
    early = prove(server_times("new_york_plus_7", start, utc(2024, 11, 1, 20, 45)))  # dernière barre vendredi 23:30
    assert date(2024, 10, 27) in [week.sunday for week in closed.concordant]
    assert date(2024, 10, 27) not in [week.sunday for week in early.concordant]
    assert closed.proved and early.proved


def test_the_refusal_names_the_first_week_and_the_total() -> None:
    result = prove(server_times("eastern_europe", *YEAR_2024))
    message = result.refusal()
    assert message.startswith("base horaire non prouvée (H1) : semaine du 2024-03-10")
    assert f"{len(result.faults)} fautes au total" in message
    assert len(result.faults) >= 4


def test_an_unreadable_time_is_a_fault() -> None:
    result = prove([*server_times("new_york_plus_7", *YEAR_2024), None])
    assert not result.proved
    assert any("illisible" in fault.reason for fault in result.faults)


def test_an_empty_dataset_is_not_proved() -> None:
    result = prove([])  # une valeur inconnue n'est jamais une preuve
    assert not result.proved
    assert result.faults


def test_a_sunday_bar_in_an_ordinary_week_is_an_opening_fault() -> None:
    times = sorted([*server_times("new_york_plus_7", *YEAR_2024), at(2024, 6, 9, 23)])
    result = prove(times)
    assert not result.proved
    assert result.faults[0].week == date(2024, 6, 9)
    assert "ouverture" in result.faults[0].reason


@pytest.mark.parametrize("monday", [at(2024, 3, 18), at(2024, 4, 8)], ids=["gap-week", "ordinary-week"])
def test_a_first_bar_at_00_45_still_opens_the_week(monday: datetime) -> None:
    """Borne acceptée de K2 et de l'ouverture vérifiée : première barre à 00:45, encore dans 00:00–00:59."""
    result = prove(without(server_times("new_york_plus_7", *YEAR_2024), monday, monday + timedelta(minutes=45)))
    assert result.proved
    assert date(2024, 3, 17) in [week.sunday for week in result.concordant]


@pytest.mark.parametrize("server", ["new_york_plus_7", "eastern_europe"])
def test_the_verdict_does_not_depend_on_the_order_of_the_bars(server: str) -> None:
    """L'importeur ne refuse pas un fichier dont les heures ne croissent pas (le contrôle qualité le signale) : le
    verdict H1 ne dépend donc pas de l'ordre des lignes."""
    times = server_times(server, *YEAR_2024)
    assert prove(list(reversed(times))) == prove(times)
    shuffled = times[1::2] + times[::2]
    assert prove(shuffled) == prove(times)


def test_the_proof_only_ever_sees_times(tmp_path: Path) -> None:
    """La preuve H1 n'est pas une exposition : ses fonctions ne reçoivent que des heures, jamais un prix, un volume ni
    un spread ; le lecteur ne prend que la colonne ``datetime``."""
    hints = get_type_hints(prove)
    assert list(inspect.signature(prove).parameters) == ["times"]
    assert hints["times"] == Iterable[datetime | None]
    assert get_type_hints(read_server_times)["return"] == list[datetime | None]
    path = tmp_path / "EURUSD_M15.csv"
    path.write_text(
        "datetime,open,high,low,close,tick_volume,spread,real_volume\n"
        "2024-03-18 00:00:00,x,x,x,x,x,x,x\n"
        "2024-03-18 00:15:00,1,2,0.5,1.5,3,12,0\n"
        "illisible,1,2,0.5,1.5,3,12,0\n",
        encoding="utf-8",
    )
    assert read_server_times(path) == [at(2024, 3, 18), at(2024, 3, 18) + STEP, None]


@pytest.mark.parametrize("text", ["2024-02-30 00:00:00", "2024-03-18 24:00:00", "2024-03-18 23:60"])
def test_a_well_shaped_but_impossible_time_is_unreadable(tmp_path: Path, text: str) -> None:
    """Une heure au bon motif mais impossible (30 février, 24:00, minute 60) est illisible : le lecteur rend ``None``,
    jamais une exception non typée, et la preuve compte la faute."""
    path = tmp_path / "EURUSD_M15.csv"
    path.write_text(
        "datetime,open,high,low,close,tick_volume,spread,real_volume\n"
        "2024-03-18 00:00:00,1,2,0.5,1.5,3,12,0\n"
        f"{text},1,2,0.5,1.5,3,12,0\n",
        encoding="utf-8",
    )
    times = read_server_times(path)
    assert times == [at(2024, 3, 18), None]
    result = prove([*server_times("new_york_plus_7", *YEAR_2024), *times])
    assert not result.proved
    assert any("illisible" in fault.reason for fault in result.faults)
