"""Contrôles d'un jeu HISTO-XM avant son import (conception v1.2) : source de prix, cohérence du manifeste avec le CSV,
appel en séance, dernière barre fermée et fraîche, ouverture des semaines, heure de cotation. Fonctions pures, données
fictives : aucune provenance n'est construite ici."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from traderia.lab.data import LabDataError, TimeBasis
from traderia.lab.data.external import histo_xm_checks as checks
from traderia.lab.data.external.h1 import expected_offset_seconds, prove

pytestmark = pytest.mark.unit

SERVER = TimeBasis("SERVER_NY_OFFSET", 7)  # hiver : serveur = UTC+2 ; été : UTC+3
QUARTER = timedelta(minutes=15)


def at(text: str) -> datetime:
    """Heure du serveur, sans fuseau."""
    return datetime.fromisoformat(text)


def text(moment: datetime) -> str:
    return f"{moment:%Y-%m-%d %H:%M:%S}"


def epoch_ms(server: datetime, *, offset_hours: int = 2) -> int:
    return int((server.replace(tzinfo=UTC) - timedelta(hours=offset_hours)).timestamp() * 1000)


def server_seconds(server: datetime) -> int:
    """``quote_time_server`` : secondes de l'échelle du serveur, jamais une heure UTC."""
    return int(server.replace(tzinfo=UTC).timestamp())


def window(start: datetime, seconds: float = 1.0, *, offset_hours: int = 2) -> list[int]:
    first = epoch_ms(start, offset_hours=offset_hours)
    return [first, first + int(seconds * 1000)]


def bars(times: list[datetime], call: datetime, *, timeframe: str = "M15", **changes: Any) -> checks.BarsFile:
    values: dict[str, Any] = {
        "timeframe": timeframe,
        "first_bar": text(times[0]),
        "last_bar": text(times[-1]),
        "window_ms": window(call),
        "times": tuple(text(moment) for moment in times),
    }
    values.update(changes)
    return checks.BarsFile(**values)


CALL = at("2026-01-06 10:07:00")  # mardi, au milieu d'un quart d'heure
LAST = at("2026-01-06 09:45:00")
TIMES = [LAST - QUARTER * n for n in range(8, -1, -1)]


def run(*files: checks.BarsFile, **changes: Any) -> tuple[str, ...]:
    values: dict[str, Any] = {
        "account_ref": "sim-histo",
        "price_source": "sim-histo-bid",
        "time_basis": SERVER,
        "files": files or (bars(TIMES, CALL),),
        "quote_time_server": server_seconds(CALL),
        "quote_window_ms": window(CALL),
    }
    values.update(changes)
    return checks.check_import(**values)


def refused(code: str, *files: checks.BarsFile, **changes: Any) -> str:
    with pytest.raises(LabDataError) as raised:
        run(*files, **changes)
    message = str(raised.value)
    assert message.startswith(f"contrôle d'import {code} : "), message
    return message


def test_a_coherent_recent_reading_passes_and_says_what_was_seen() -> None:
    notes = " ".join(run())
    assert "C6" in notes and "indice favorable" in notes


@pytest.mark.parametrize("price_source", ["sim-histo", "sim-other-bid", "sim-histo-ask"])
def test_c1_the_price_source_is_the_account_bid(price_source: str) -> None:
    refused("C1", price_source=price_source)


@pytest.mark.parametrize("key", ["first_bar", "last_bar"])
def test_c2_the_manifest_bounds_are_those_of_the_csv(key: str) -> None:
    refused("C2", bars(TIMES, CALL, **{key: text(LAST - QUARTER * 2)}))


def test_c2_every_file_is_checked() -> None:
    minute = bars(TIMES, CALL, timeframe="M1", last_bar=text(LAST - QUARTER))
    assert "M1" in refused("C2", bars(TIMES, CALL), minute)


@pytest.mark.parametrize("which", ["files", "quote"])
def test_c2_a_window_longer_than_120_seconds_is_refused(which: str) -> None:
    accepted, too_long = window(CALL, 120.0), window(CALL, 120.001)
    if which == "files":
        run(bars(TIMES, CALL, window_ms=accepted))
        refused("C2", bars(TIMES, CALL, window_ms=too_long))
    else:
        run(quote_window_ms=accepted)
        refused("C2", quote_window_ms=too_long)


@pytest.mark.parametrize("which", ["files", "quote"])
def test_c2_a_small_inversion_is_reordered_and_noted(which: str) -> None:
    accepted, inverted = window(CALL, -60.0), window(CALL, -60.001)
    if which == "files":
        notes = run(bars(TIMES, CALL, window_ms=accepted))
        refused("C2", bars(TIMES, CALL, window_ms=inverted))
    else:
        notes = run(quote_window_ms=accepted)
        refused("C2", quote_window_ms=inverted)
    assert "inversée" in " ".join(notes)


@pytest.mark.parametrize("value", [None, [1], [1, 2, 3], [True, 2], ["1", "2"], [1.0, 2.0]])
def test_c2_an_unreadable_window_is_refused(value: object) -> None:
    refused("C2", bars(TIMES, CALL, window_ms=value))
    refused("C2", quote_window_ms=value)


@pytest.mark.parametrize(
    ("moment", "inside"),
    [
        ("2026-01-05 00:29:59", False),  # lundi
        ("2026-01-05 00:30:00", True),
        ("2026-01-08 23:45:00", True),  # jeudi
        ("2026-01-08 23:45:01", False),
        ("2026-01-09 20:00:00", True),  # vendredi
        ("2026-01-09 20:00:01", False),
        ("2026-01-10 10:00:00", False),  # samedi
        ("2026-01-11 10:00:00", False),  # dimanche
        ("2026-12-23 10:00:00", True),
        ("2026-12-24 10:00:00", False),
        ("2026-12-25 10:00:00", False),
        ("2026-12-31 10:00:00", False),
        ("2027-01-01 10:00:00", False),
    ],
)
def test_c3_the_call_falls_in_a_normal_session(moment: str, inside: bool) -> None:
    call = at(moment)
    last = call - timedelta(minutes=16)
    times = [last - QUARTER, last]
    quote = {"quote_time_server": server_seconds(call), "quote_window_ms": window(call)}
    if inside:
        run(bars(times, call, window_ms=window(call, 0)), **quote)
    else:
        assert "fraîcheur non vérifiable" in refused("C3", bars(times, call, window_ms=window(call, 0)), **quote)


def test_c3_the_offset_is_that_of_the_day_of_the_call() -> None:
    """En été le serveur est à UTC+3 : la même heure UTC tombe une heure plus tard que l'hiver."""
    call = at("2026-07-10 20:30:00")  # vendredi d'été : hors séance seulement avec UTC+3
    last = at("2026-07-10 20:00:00")
    summer = window(call, offset_hours=3)
    refused(
        "C3",
        bars([last - QUARTER, last], call, window_ms=summer),
        quote_time_server=server_seconds(call),
        quote_window_ms=summer,
    )


@pytest.mark.parametrize(("seconds", "closed"), [(840, True), (839, False)])
def test_c4_the_last_bar_is_closed_at_the_end_of_the_call(seconds: int, closed: bool) -> None:
    end = LAST + timedelta(seconds=seconds)
    file = bars(TIMES, CALL, window_ms=window(end, 0))
    if closed:
        run(file)
    else:
        refused("C4", file)


@pytest.mark.parametrize(("seconds", "fresh"), [(1860, True), (1861, False)])
def test_c5_the_last_bar_is_recent_at_the_start_of_the_call(seconds: int, fresh: bool) -> None:
    file = bars(TIMES, CALL, window_ms=window(LAST + timedelta(seconds=seconds)))
    if fresh:
        run(file)
    else:
        refused("C5", file)


def weeks_of_bars(first_monday: datetime, weeks: int, *, late: frozenset[int] = frozenset()) -> list[datetime]:
    """Quelques barres par semaine, du lundi à l'ouverture au vendredi 23:45 ; les semaines ``late`` (rangs) ouvrent à
    00:15."""
    times: list[datetime] = []
    for index in range(weeks):
        monday = first_monday + timedelta(weeks=index)
        times.append(monday + (QUARTER if index in late else timedelta()))
        times.append(monday + timedelta(days=4, hours=23, minutes=45))
    return times


def history(times: list[datetime]) -> str:
    """Contrôle un long historique, lu le mardi qui suit sa dernière semaine."""
    last = times[-1] + timedelta(days=3, hours=10) + timedelta(minutes=15)  # lundi suivant 10:00
    call = last + timedelta(minutes=22)
    full = [*times, last]
    hours = expected_offset_seconds(SERVER, call.replace(tzinfo=UTC)) // 3600  # été ou hiver à la date de l'appel
    read = window(call, offset_hours=hours)
    return " ".join(run(bars(full, call, window_ms=read), quote_time_server=server_seconds(call), quote_window_ms=read))


FIRST_MONDAY = at("2026-01-05 00:00:00")  # dix semaines sans fête, jusqu'au 13/03


def test_c6_ten_percent_of_late_weeks_is_accepted_and_noted() -> None:
    notes = history(weeks_of_bars(FIRST_MONDAY, 10, late=frozenset({3})))
    assert "1 semaine(s) sur 10" in notes and "plus longue suite : 1" in notes and "samedi : 0" in notes


def test_c6_more_than_ten_percent_is_refused_with_what_is_needed_to_decide() -> None:
    times = weeks_of_bars(FIRST_MONDAY, 10, late=frozenset({3, 4}))
    saturday = times[9] + timedelta(minutes=15)  # une barre le samedi à 00:00
    times.insert(10, saturday)
    with pytest.raises(LabDataError) as raised:
        history(times)
    message = str(raised.value)
    assert message.startswith("contrôle d'import C6 : 2 semaine(s) sur 10")
    assert "2026 : 2 sur 10" in message
    assert "lundi 00:00 : 8" in message and "lundi 00:15 : 2" in message
    assert "2026-01-25" in message and "2026-02-01" in message  # semaines nommées par leur dimanche
    assert "samedi : 1" in message
    assert "1.03" not in message  # aucun prix


def test_c6_leaves_out_holiday_and_partial_weeks() -> None:
    times = weeks_of_bars(at("2025-12-15 00:00:00"), 5, late=frozenset({1, 2}))  # semaines du 25/12 et du 1/1
    assert "0 semaine(s) sur 3" in history(times)


def test_c6_counts_the_same_complete_weeks_as_the_h1_proof() -> None:
    times = weeks_of_bars(at("2024-02-26 00:00:00"), 37)  # avec les semaines d'écart de mars et d'octobre 2024
    proof = prove(times)
    assert not [fault for fault in proof.faults if fault.week is not None]
    counted = proof.open_checked_weeks + len(proof.concordant)
    assert f"0 semaine(s) sur {counted}" in history(times)


@pytest.mark.parametrize(
    ("seconds", "word"),
    [
        (60, "indice favorable"),
        (-60, "indice favorable"),
        (-61, "non concluant"),
        (-86_400, "non concluant"),
    ],
)
def test_c7_the_quote_time_is_noted(seconds: int, word: str) -> None:
    notes = run(quote_window_ms=window(CALL, 0), quote_time_server=server_seconds(CALL) + seconds)
    assert word in " ".join(notes)


def test_c7_an_unmeasured_quote_time_is_noted() -> None:
    assert "non mesurée" in " ".join(run(quote_time_server=None))


def test_c7_a_quote_from_the_future_is_refused() -> None:
    refused("C7", quote_window_ms=window(CALL, 0), quote_time_server=server_seconds(CALL) + 61)


@pytest.mark.parametrize("value", [True, "1767693600", 1.5])
def test_c7_an_unreadable_quote_time_is_refused(value: object) -> None:
    refused("C7", quote_time_server=value)


MINUTE = timedelta(minutes=1)
LAST_MINUTE = at("2026-01-06 10:06:00")
MINUTES = [LAST_MINUTE - MINUTE * n for n in range(8, -1, -1)]


def minute_bars(call: datetime = CALL, **changes: Any) -> checks.BarsFile:
    return bars(MINUTES, call, timeframe="M1", **changes)


def names_m1(message: str) -> bool:
    """« M15 » contient « M1 » : l'unité se cherche comme un mot entier."""
    return re.search(r"\bM1\b", message) is not None


def test_the_notes_name_every_unit_that_was_judged() -> None:
    alone, both = run()[0], run(bars(TIMES, CALL), minute_bars())[0]
    assert "M15" in alone and not names_m1(alone)
    assert "M15" in both and names_m1(both)


def test_c3_is_judged_on_the_call_of_every_file() -> None:
    saturday = window(at("2026-01-10 10:00:00"))
    assert names_m1(refused("C3", bars(TIMES, CALL), minute_bars(window_ms=saturday)))


@pytest.mark.parametrize(("seconds", "closed"), [(0, True), (-1, False)])
def test_c4_uses_the_length_of_the_bar_of_each_file(seconds: int, closed: bool) -> None:
    """Une M1 dure une minute : avec la tolérance, seule une barre ouverte après la fin de l'appel est refusée."""
    minute = minute_bars(window_ms=window(LAST_MINUTE + timedelta(seconds=seconds), 0))
    if closed:
        run(bars(TIMES, CALL), minute)
    else:
        assert names_m1(refused("C4", bars(TIMES, CALL), minute))


@pytest.mark.parametrize(("seconds", "fresh"), [(1860, True), (1861, False)])
def test_c5_has_the_same_threshold_for_every_file(seconds: int, fresh: bool) -> None:
    minute = minute_bars(window_ms=window(LAST_MINUTE + timedelta(seconds=seconds)))
    if fresh:
        run(bars(TIMES, CALL), minute)
    else:
        assert names_m1(refused("C5", bars(TIMES, CALL), minute))


def test_c5_a_minute_file_stopped_three_days_earlier_is_refused() -> None:
    old = [moment - timedelta(days=3) for moment in MINUTES]
    assert names_m1(refused("C5", bars(TIMES, CALL), bars(old, CALL, timeframe="M1")))


def test_c4_judges_the_latest_time_of_the_csv_not_its_last_row() -> None:
    times = [*TIMES[:-1], LAST + QUARTER * 4, LAST]
    refused("C4", bars(times, CALL))


@pytest.mark.parametrize("value", [10**17, 10**20, -(10**17)])
def test_c2_an_instant_out_of_range_is_refused(value: int) -> None:
    refused("C2", bars(TIMES, CALL, window_ms=[value, value + 1000]))
    refused("C2", quote_window_ms=[value, value + 1000])


@pytest.mark.parametrize("value", [10**20, -(10**17)])
def test_c7_a_quote_time_out_of_range_is_refused(value: int) -> None:
    refused("C7", quote_time_server=value)


@pytest.mark.parametrize("suffix", ["+02:00", "Z"])
def test_c2_a_csv_time_with_a_time_zone_is_refused(suffix: str) -> None:
    times = tuple(text(moment) + suffix for moment in TIMES)
    refused("C2", replace(bars(TIMES, CALL), times=times, first_bar=times[0], last_bar=times[-1]))


@pytest.mark.parametrize(("row", "value"), [(-1, "9999-12-31 23:50:00"), (0, "0001-01-01 00:00:00")])
def test_c2_a_csv_date_out_of_range_is_refused(row: int, value: str) -> None:
    times = [text(moment) for moment in TIMES]
    times[row] = value
    refused("C2", replace(bars(TIMES, CALL), times=tuple(times), first_bar=times[0], last_bar=times[-1]))


def full_weeks(weeks: int, *, holes: frozenset[int] = frozenset(), first_monday: str = "2026-01-05") -> list[datetime]:
    """Une barre chaque jour ouvré à 00:00 et la clôture du vendredi ; les semaines ``holes`` (rangs) n'ont rien le
    mercredi."""
    times: list[datetime] = []
    for index in range(weeks):
        monday = at(f"{first_monday} 00:00:00") + timedelta(weeks=index)
        times.extend(monday + timedelta(days=day) for day in range(5) if not (day == 2 and index in holes))
        times.append(monday + timedelta(days=4, hours=23, minutes=45))
    return times


@pytest.mark.parametrize(("holes", "count"), [(frozenset(), 0), (frozenset({1}), 1)])
def test_c6_says_it_judges_the_opening_only_and_counts_the_weeks_with_a_missing_day(
    holes: frozenset[int], count: int
) -> None:
    notes = history(full_weeks(5, holes=holes))
    assert "ne juge que l'ouverture" in notes
    assert f"jour ouvré entier sans barre : {count}" in notes
    assert ("2026-01-11" in notes) is bool(count)  # la semaine est nommée par son dimanche


def test_c6_a_long_list_of_weeks_with_a_missing_day_is_cut_after_the_first_ten() -> None:
    notes = history(full_weeks(12, holes=frozenset(range(12))))  # du 05/01 au 27/03, sans fête
    assert "jour ouvré entier sans barre : 12" in notes
    assert "2026-03-08" in notes and "2026-03-15" not in notes


def test_c6_a_holiday_week_with_a_missing_day_is_not_counted() -> None:
    times = full_weeks(5, holes=frozenset({1, 2}), first_monday="2025-12-15")  # semaines du 25/12 et du 1/1
    assert "jour ouvré entier sans barre : 0" in history(times)
