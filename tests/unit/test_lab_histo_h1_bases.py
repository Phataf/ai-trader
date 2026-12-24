"""Règle H1 2.0.0, ouvertures et clôtures : deux bases déclarables (New York + 7 h et Europe de l'Est), deux
contre-hypothèses (UTC+2, UTC+3), marché ouvert du dimanche 17:00 au vendredi 17:00 à New York (H-IMPORT-06). Toutes
les données sont fictives."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from tests.h1_fictitious import fictitious_bars
from traderia.lab.data import TimeBasis
from traderia.lab.data.external.h1 import (
    BASES,
    DECLARABLE,
    EASTERN_EUROPE,
    H1_RULE_VERSION,
    NEW_YORK_PLUS_7,
    decide,
    expected_offset_seconds,
    judge,
)

YEARS = (date(2024, 1, 7), date(2025, 12, 14))
EUROPE_BASIS = TimeBasis("SERVER_EASTERN_EUROPE")
NEW_YORK_BASIS = TimeBasis("SERVER_NY_OFFSET", 7)
LABELS = ("New York + 7 h", "Europe de l'Est", "UTC+2", "UTC+3")


def at(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> datetime:
    """Heure du serveur, sans fuseau."""
    return datetime(year, month, day, hour, minute)  # noqa: DTZ001 - heure du serveur, sans fuseau


def times(server: str, start: date = YEARS[0], end: date = YEARS[1]) -> list[datetime]:
    return [when for when, _ in fictitious_bars(server, start, end, shape="flat")]


def faulty_weeks(server_times: list[datetime], base_server: str = "eastern_europe") -> list[date | None]:
    base = EASTERN_EUROPE if base_server == "eastern_europe" else NEW_YORK_PLUS_7
    return [fault.week for fault in judge(server_times, base).faults if fault.week is not None]


def test_the_closed_list_of_bases() -> None:
    assert H1_RULE_VERSION == "2.0.0"
    assert tuple(base.label for base in BASES) == LABELS
    assert DECLARABLE == {NEW_YORK_BASIS: NEW_YORK_PLUS_7, EUROPE_BASIS: EASTERN_EUROPE}


def test_the_eastern_europe_basis_converts_and_names_itself() -> None:
    assert EUROPE_BASIS.to_utc(at(2024, 3, 18, 0)) == datetime(2024, 3, 17, 22, tzinfo=UTC)
    assert EUROPE_BASIS.to_utc(at(2024, 7, 1, 0)) == datetime(2024, 6, 30, 21, tzinfo=UTC)
    assert EUROPE_BASIS.to_utc(at(2024, 3, 31, 3, 30)) is None  # heure sautée au printemps
    assert EUROPE_BASIS.to_utc(at(2024, 10, 27, 3, 30)) == datetime(2024, 10, 27, 0, 30, tzinfo=UTC)  # première
    assert EUROPE_BASIS.describe() == (
        "heure du serveur = heure d'Europe de l'Est (Europe/Athens, changements d'heure européens), convertie en UTC ; "
        "heure ambiguë : première occurrence ; heure inexistante : ligne écartée"
    )
    with pytest.raises(ValueError, match="aucun décalage"):
        TimeBasis("SERVER_EASTERN_EUROPE", 1)


def test_athens_switches_at_the_same_instants_as_berlin() -> None:
    athens, berlin = ZoneInfo("Europe/Athens"), ZoneInfo("Europe/Berlin")
    moment, end = datetime(2022, 1, 1, tzinfo=UTC), datetime(2028, 1, 1, tzinfo=UTC)
    while moment < end:
        gap = moment.astimezone(athens).utcoffset(), moment.astimezone(berlin).utcoffset()
        assert gap[0] is not None and gap[1] is not None and gap[0] - gap[1] == timedelta(hours=1), moment
        moment += timedelta(hours=1)


def test_the_expected_offset_of_the_european_basis() -> None:
    assert expected_offset_seconds(EUROPE_BASIS, datetime(2026, 12, 21, 10, tzinfo=UTC)) == 7200
    assert expected_offset_seconds(EUROPE_BASIS, datetime(2027, 3, 18, 10, tzinfo=UTC)) == 7200
    assert expected_offset_seconds(NEW_YORK_BASIS, datetime(2027, 3, 18, 10, tzinfo=UTC)) == 10800


@pytest.mark.parametrize(
    ("server", "declared", "proved"),
    [
        ("new_york_plus_7", NEW_YORK_PLUS_7, True),
        ("new_york_plus_7", EASTERN_EUROPE, False),
        ("eastern_europe", EASTERN_EUROPE, True),
        ("eastern_europe", NEW_YORK_PLUS_7, False),
        ("utc_plus_2", NEW_YORK_PLUS_7, False),
        ("utc_plus_2", EASTERN_EUROPE, False),
        ("utc_plus_3", NEW_YORK_PLUS_7, False),
        ("utc_plus_3", EASTERN_EUROPE, False),
    ],
)
def test_only_the_declared_and_unique_basis_is_proved(server: str, declared: object, proved: bool) -> None:
    assert declared in (NEW_YORK_PLUS_7, EASTERN_EUROPE)
    verdict = decide(times(server), declared)
    assert (verdict.refusal_reason is None) is proved
    if not proved:
        assert verdict.refusal_reason is not None
        assert verdict.refusal_reason.startswith("base horaire non prouvée (H1)")
        for label in LABELS:  # le refus donne le nombre de fautes de chaque base
            assert f"{label} : " in verdict.refusal_reason


@pytest.mark.parametrize("sunday", [date(2024, 3, 10), date(2024, 10, 27)], ids=["spring", "autumn"])
def test_a_gap_week_under_the_european_basis(sunday: date) -> None:
    clean = times("eastern_europe")
    assert judge(clean, EASTERN_EUROPE).faults == ()
    start = datetime.combine(sunday, datetime.min.time())
    assert start + timedelta(hours=23) in clean  # ouverture du dimanche 23:00, admise
    early = start + timedelta(hours=22, minutes=45)
    late = start + timedelta(days=5, hours=23)  # vendredi 23:00 : après la clôture attendue
    assert faulty_weeks([*clean, early]) == [sunday]
    assert faulty_weeks([*clean, late]) == [sunday]


def test_only_the_opening_bar_may_be_missing() -> None:
    clean = times("eastern_europe")
    monday = at(2024, 6, 10)
    assert faulty_weeks([t for t in clean if t != monday]) == []  # 00:15 est dans l'heure
    holed = [t for t in clean if not monday <= t < monday + timedelta(hours=1)]
    assert faulty_weeks(holed) == [date(2024, 6, 9)]


def test_a_bar_outside_the_hours_is_a_fault_in_a_holiday_week() -> None:
    clean = times("eastern_europe")
    extra = at(2024, 12, 22, 23)  # semaine du 25/12 : ouverture attendue le lundi à 00:00
    assert faulty_weeks([*clean, extra]) == [date(2024, 12, 22)]


def test_a_bar_outside_the_hours_is_a_fault_in_a_partial_week() -> None:
    clean = [t for t in times("eastern_europe") if t >= at(2024, 1, 10)]  # le jeu commence un mercredi
    assert faulty_weeks(clean) == []
    assert faulty_weeks([*clean, at(2024, 1, 13, 1)]) == [date(2024, 1, 7)]  # samedi : après la clôture


def test_an_early_close_is_not_a_fault() -> None:
    clean = times("eastern_europe")
    early = [t for t in clean if not at(2024, 6, 14, 18) <= t < at(2024, 6, 15)]
    assert judge(early, EASTERN_EUROPE).faults == ()


def test_a_change_of_rule_during_the_period_leaves_no_clean_basis() -> None:
    mixed = times("new_york_plus_7", end=date(2024, 12, 29)) + times("eastern_europe", date(2025, 1, 5))
    assert all(judge(mixed, base).faults for base in BASES)
    for declared in DECLARABLE.values():
        assert decide(mixed, declared).refusal_reason is not None


def test_the_floor_still_applies_to_the_declared_basis() -> None:
    spring_only = times("eastern_europe", date(2025, 1, 5), date(2025, 4, 6))
    verdict = decide(spring_only, EASTERN_EUROPE)
    assert verdict.refusal_reason is not None
    assert "semaines d'écart concordantes : 3 (4 exigées)" in verdict.refusal_reason


def test_two_bases_without_a_fault_are_never_decided() -> None:
    winter = times("eastern_europe", date(2025, 1, 5), date(2025, 2, 23))  # aucune semaine d'écart
    verdict = decide(winter, EASTERN_EUROPE)
    assert verdict.refusal_reason is not None and "ne départage pas" in verdict.refusal_reason


def test_the_sentence_of_the_notes() -> None:
    europe = decide(times("eastern_europe"), EASTERN_EUROPE).declared_result
    new_york = decide(times("new_york_plus_7"), NEW_YORK_PLUS_7).declared_result
    text = europe.sentence(offset_seconds=7200, measured_at="2026-12-21T10:00:00Z")
    assert "règle 2.0.0" in text and "dimanche entre 23:00 et 23:59" in text
    assert "Deuxième hypothèse, choisie après un refus." in text and "Déduit des barres" in text
    other = new_york.sentence(offset_seconds=7200, measured_at="2026-12-21T10:00:00Z")
    assert "lundi entre 00:00 et 00:59" in other and "Déduit des barres" in other
    assert "Deuxième hypothèse" not in other
