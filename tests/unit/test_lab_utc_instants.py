"""Instants convertis en UTC avant tout calcul de journée : début du jour du serveur (``_floor``) et barres ``D1``.

Le contrat ``Bar`` refuse tout décalage non nul, mais pas un fuseau autre qu'UTC dont le décalage est nul à cet instant.
Ces tests donnent les mêmes instants dans plusieurs fuseaux : UTC, ``Europe/Paris`` (fuseau fictif de test) et deux
fuseaux **fictifs** à dates de changement d'heure fixes, l'un à décalage négatif (− 5 h, − 4 h l'été), l'autre nul
l'hiver (+ 1 h l'été). Ils couvrent les jours de changement d'heure européens et américains de 2026. Aucun fuseau ni
aucune journée n'est celui de XM ; données fictives.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from datetime import UTC, datetime, timedelta, tzinfo
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import duckdb
import pytest

from tests.lab_backtest_support import bar
from traderia.core.contracts import DataOrigin
from traderia.core.contracts.market import Bar
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.lab.backtest import BarSeries, aggregate
from traderia.lab.registry.server_day import UTC_MIDNIGHT, DayStart, ServerDay, ServerDayError
from traderia.storage.market import MarketStore, initialize_root

HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


class FictitiousZone(tzinfo):
    """Fuseau fictif : décalage d'hiver, décalage d'été, et dates de changement fixes (instants UTC)."""

    def __init__(self, name: str, winter: timedelta, summer: timedelta, begins: datetime, ends: datetime) -> None:
        self._name = name
        self._winter = winter
        self._summer = summer
        self._begins = begins.replace(tzinfo=None)
        self._ends = ends.replace(tzinfo=None)

    def _is_summer(self, utc: datetime) -> bool:
        return self._begins <= utc < self._ends

    def utcoffset(self, dt: datetime | None) -> timedelta:
        if dt is None:
            return self._winter
        wall = dt.replace(tzinfo=None)
        summer = self._is_summer(wall - self._summer)
        winter = not self._is_summer(wall - self._winter)
        if summer and winter:  # heure répétée de l'automne
            return self._summer if dt.fold == 0 else self._winter
        return self._summer if summer else self._winter

    def dst(self, dt: datetime | None) -> timedelta:
        return self.utcoffset(dt) - self._winter

    def tzname(self, dt: datetime | None) -> str:
        return self._name

    def fromutc(self, dt: datetime) -> datetime:
        utc = dt.replace(tzinfo=None)
        offset = self._summer if self._is_summer(utc) else self._winter
        wall = utc + offset
        repeated = offset == self._winter and self._is_summer(wall - self._summer)
        return wall.replace(tzinfo=self, fold=1 if repeated else 0)


NEGATIVE = FictitiousZone(
    "fictif-negatif",
    -5 * HOUR,
    -4 * HOUR,
    datetime(2026, 3, 8, 7, 0, tzinfo=UTC),
    datetime(2026, 11, 1, 6, 0, tzinfo=UTC),
)
"""Décalage négatif, changement d'heure aux dates américaines de 2026 (2 h locales)."""

ZERO_IN_WINTER = FictitiousZone(
    "fictif-nul-l-hiver",
    timedelta(0),
    HOUR,
    datetime(2026, 3, 29, 1, 0, tzinfo=UTC),
    datetime(2026, 10, 25, 1, 0, tzinfo=UTC),
)
"""Décalage nul l'hiver, + 1 h l'été, aux dates européennes de 2026 : un instant d'hiver passe le contrat ``Bar``."""

ZONES: tuple[tzinfo, ...] = (UTC, ZoneInfo("Europe/Paris"), NEGATIVE, ZERO_IN_WINTER)
ZONE_IDS = ("utc", "positif", "negatif", "nul-l-hiver")

CHANGE_DAYS = (
    datetime(2026, 3, 8, tzinfo=UTC),  # américain, printemps
    datetime(2026, 3, 29, tzinfo=UTC),  # européen, printemps
    datetime(2026, 10, 25, tzinfo=UTC),  # européen, automne
    datetime(2026, 11, 1, tzinfo=UTC),  # américain, automne
)


def changing_day() -> ServerDay:
    """Jour du serveur fictif qui change d'heure : 22 h UTC l'hiver, 21 h UTC l'été (dates européennes)."""
    return ServerDay(
        server_day_id="fictitious-changing-day",
        version="1.0.0",
        price_source="sim-test",
        starts=(
            DayStart(since=datetime(2025, 12, 1, tzinfo=UTC), utc_minute=1320),
            DayStart(since=datetime(2026, 3, 29, 21, 0, tzinfo=UTC), utc_minute=1260),
            DayStart(since=datetime(2026, 10, 25, 21, 0, tzinfo=UTC), utc_minute=1320),
        ),
        basis="DECLARED_ASSUMPTION",
        reference="valeur fictive de test",
    )


SERVER_DAYS = (UTC_MIDNIGHT, changing_day())


def hours_around(day: datetime, days: int = 3) -> Iterator[datetime]:
    moment = day - days * DAY
    while moment < day + days * DAY:
        yield moment
        moment += HOUR


def is_utc(moment: datetime) -> bool:
    return moment.tzinfo is UTC


# --- début du jour du serveur ------------------------------------------------------------------------------------


@pytest.mark.parametrize("zone", ZONES, ids=ZONE_IDS)
@pytest.mark.parametrize("server_day", SERVER_DAYS, ids=["minuit-utc", "jour-qui-change"])
def test_a_day_start_is_the_same_instant_in_every_zone(zone: tzinfo, server_day: ServerDay) -> None:
    for change in CHANGE_DAYS:
        for moment in hours_around(change):
            start = server_day.start_of(moment.astimezone(zone))
            assert start == server_day.start_of(moment), (zone, moment)
            assert is_utc(start), (zone, moment, start.tzinfo)


@pytest.mark.parametrize("zone", ZONES, ids=ZONE_IDS)
def test_a_day_is_known_at_its_real_end_in_every_zone(zone: tzinfo) -> None:
    server_day = changing_day()
    for change in CHANGE_DAYS:
        for moment in hours_around(change):
            start = server_day.start_of(moment)
            known = server_day.known_at(start.astimezone(zone))
            assert known == server_day.known_at(start), (zone, start)
            assert is_utc(known), (zone, start, known.tzinfo)


@pytest.mark.parametrize("server_day", SERVER_DAYS, ids=["minuit-utc", "jour-qui-change"])
def test_an_instant_without_zone_is_refused_never_interpreted(server_day: ServerDay) -> None:
    for aware in (datetime(2026, 3, 29, 12, 0, tzinfo=UTC), datetime(2026, 7, 6, 9, 0, tzinfo=UTC)):
        naive = aware.replace(tzinfo=None)
        with pytest.raises(ServerDayError, match="sans fuseau"):
            server_day.start_of(naive)
        with pytest.raises(ServerDayError, match="sans fuseau"):
            server_day.known_at(naive)


# --- barres D1 agrégées ------------------------------------------------------------------------------------------


def hourly(moments: Sequence[datetime]) -> BarSeries:
    return BarSeries([bar(moment, "100", "101", "99", "100.5") for moment in moments])


def winter_hours() -> list[datetime]:
    """Heures d'hiver jusqu'au changement européen du printemps : seuls instants que le fuseau nul l'hiver peut porter
    dans une barre."""
    end = datetime(2026, 3, 29, 1, 0, tzinfo=UTC)
    return [moment for moment in hours_around(datetime(2026, 3, 27, tzinfo=UTC), 4) if moment < end]


def daily(series: BarSeries, server_day: ServerDay) -> list[tuple[datetime, datetime, Decimal, Decimal, int]]:
    result = aggregate(series, "D1", server_day)
    return [
        (item.open_time_utc, known, item.high, item.close, item.tick_volume)
        for item, known in zip(result.bars, result.available, strict=True)
    ]


@pytest.mark.parametrize("server_day", SERVER_DAYS, ids=["minuit-utc", "jour-qui-change"])
def test_daily_bars_from_a_zone_at_zero_offset_in_winter_are_those_of_utc(server_day: ServerDay) -> None:
    """Le contrat ``Bar`` accepte ces instants (décalage nul) : la journée doit pourtant se compter en UTC, y compris
    celle du changement d'heure, connue à sa fin réelle."""
    moments = winter_hours()
    expected = daily(hourly(moments), server_day)
    found = daily(hourly([moment.astimezone(ZERO_IN_WINTER) for moment in moments]), server_day)
    assert found == expected
    assert all(is_utc(opened) and is_utc(known) for opened, known, *_ in found)


STORE_ZONES = ("UTC", "Europe/Paris", "UTC-5")
"""Fuseaux de session DuckDB simulés pour la machine : nul, positif à changement d'heure, négatif fixe."""


@pytest.fixture
def session_zone(monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> str:
    """Chaque connexion DuckDB part dans le fuseau simulé de la machine, avant que le magasin ne s'en serve."""
    zone: str = request.param
    original = duckdb.connect

    def connect(*args: Any, **kwargs: Any) -> duckdb.DuckDBPyConnection:
        connection = original(*args, **kwargs)
        connection.execute(f"SET TimeZone = '{zone}'")
        return connection

    monkeypatch.setattr(duckdb, "connect", connect)
    return zone


@pytest.mark.parametrize("session_zone", STORE_ZONES, indirect=True)
@pytest.mark.parametrize("server_day", SERVER_DAYS, ids=["minuit-utc", "jour-qui-change"])
def test_daily_bars_read_from_the_store_are_the_same_in_every_machine_zone(
    tmp_path: Path, session_zone: str, server_day: ServerDay
) -> None:
    """Garde : le magasin ouvre ses sessions en UTC ; les journées agrégées ne dépendent pas du fuseau de la machine."""
    moments = [moment for change in CHANGE_DAYS for moment in hours_around(change, 2)]
    written = hourly(moments)
    clock = FixedClock(moments[-1] + DAY)
    initialize_root(tmp_path / "market", EnvironmentKind.SIMULATION, clock)
    store = MarketStore(tmp_path / "market", clock, kind=EnvironmentKind.SIMULATION)
    store.write("bars", list(written.bars))
    with store.connect() as connection:
        rows = connection.execute("SELECT open_time_utc FROM bars ORDER BY open_time_utc").fetchall()
    read = BarSeries(
        [
            Bar.model_validate({**item.model_dump(), "open_time_utc": row[0]})
            for item, row in zip(written.bars, rows, strict=True)
        ]
    )
    assert [item.open_time_utc for item in read.bars] == moments
    assert read.data_origin is DataOrigin.SIMULATED
    assert daily(read, server_day) == daily(written, server_day)
