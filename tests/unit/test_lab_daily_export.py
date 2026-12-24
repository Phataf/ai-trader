"""Série ``D1`` à la journée du serveur : contrôle qualité sur la journée déclarée, export d'un jeu ``SIMULATED``.

Le contrôle garde minuit UTC par défaut. Une autre journée se nomme dans une liste fermée, pour la ``D1`` seulement ;
l'alignement reste jugé, jamais supprimé. Données fictives."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from traderia.core.contracts import Bar, DataOrigin
from traderia.core.contracts.lab import DatasetDescriptor, quality_verdict
from traderia.core.ports import FixedClock
from traderia.lab.backtest import daily_export
from traderia.lab.backtest.daily_export import DAILY_GENERATOR, export_daily
from traderia.lab.backtest.feed import BarSeries, aggregate
from traderia.lab.data import DatasetCatalog, check_bars, generate_simulated, recheck
from traderia.lab.data.catalog import LabDataError
from traderia.lab.data.recheck import recheck_dataset
from traderia.lab.data.server_days import NEW_YORK_17, declared_day, known_day
from traderia.lab.data.simulated import SimulationParameters, VolatilityRegime
from traderia.lab.registry.server_day import UTC_MIDNIGHT, DayStart, ServerDay, ServerDayError
from traderia.storage.dataset_bars import DatasetBars
from traderia.storage.shifted_bars import ShiftedBars

pytestmark = pytest.mark.unit

SOURCE = "sim-regime-gbm-bars-seed-5"
SUMMER = datetime(2024, 7, 1, 21, tzinfo=UTC)  # lundi 17 h à New York, heure d'été
WINTER = datetime(2024, 1, 8, 22, tzinfo=UTC)  # lundi 17 h à New York, heure d'hiver
DAY = timedelta(days=1)
NOW = datetime(2026, 12, 21, tzinfo=UTC)
REAL_ORIGINS = (DataOrigin.XM_DEMO, DataOrigin.EXTERNAL_HISTORICAL)


def new_york() -> ServerDay:
    return known_day(NEW_YORK_17, price_source=SOURCE)


def daily(first: datetime, count: int = 4) -> list[Bar]:
    return [
        Bar(
            account_ref="sim-lab",
            symbol="TEST",
            timeframe="D1",
            open_time_utc=first + index * DAY,
            open=Decimal("1.10"),
            high=Decimal("1.12"),
            low=Decimal("1.09"),
            close=Decimal("1.11") + index * Decimal("0.001"),
            tick_volume=100,
            spread_points=9,
            data_origin=DataOrigin.SIMULATED,
        )
        for index in range(count)
    ]


def errors(bars: list[Bar], **options: Any) -> list[tuple[str, int]]:
    found = check_bars(bars, symbol="TEST", timeframe="D1", **options)
    return [(f.check, f.count) for f in found if f.severity == "ERROR"]


# --- contrôle qualité -------------------------------------------------------------------------------------------------


def test_the_default_day_is_midnight_utc_and_changes_nothing() -> None:
    midnight = datetime(2024, 1, 8, tzinfo=UTC)
    for bars in (daily(midnight), daily(WINTER), daily(SUMMER)):
        plain = check_bars(bars, symbol="TEST", timeframe="D1")
        assert plain == check_bars(bars, symbol="TEST", timeframe="D1", server_day=UTC_MIDNIGHT)
    assert errors(daily(midnight)) == []
    assert errors(daily(WINTER)) == [("MISALIGNED", 4)]


@pytest.mark.parametrize("first", [SUMMER, WINTER])
def test_a_daily_bar_is_aligned_on_the_declared_day_in_both_seasons(first: datetime) -> None:
    assert errors(daily(first), server_day=new_york()) == []
    for off in (-1, 1):
        assert errors(daily(first + timedelta(hours=off)), server_day=new_york()) == [("MISALIGNED", 4)]
    assert errors(daily(first.replace(hour=0)), server_day=new_york()) == [("MISALIGNED", 4)]


def test_the_report_names_the_day_it_used() -> None:
    day = new_york()
    found = check_bars(daily(WINTER), symbol="TEST", timeframe="D1", server_day=day)
    (note,) = [f for f in found if f.check == "MISALIGNED"]
    assert note.severity == "INFO" and day.label in note.detail
    assert quality_verdict([note]) == "PASS"


@pytest.mark.parametrize("timeframe", ["M15", "H1"])
def test_another_unit_refuses_a_declared_day(timeframe: Any) -> None:
    bars = [bar.model_copy(update={"timeframe": timeframe}) for bar in daily(WINTER)]
    with pytest.raises(ValueError, match="D1"):
        check_bars(bars, symbol="TEST", timeframe=timeframe, server_day=new_york())


def test_the_days_are_a_closed_list_that_follows_new_york() -> None:
    day = new_york()
    in_2024 = [item for item in day.starts if item.since.year == 2024]
    assert [(item.since, item.utc_minute) for item in in_2024] == [
        (datetime(2024, 3, 10, 7, tzinfo=UTC), 21 * 60),
        (datetime(2024, 11, 3, 6, tzinfo=UTC), 22 * 60),
    ]
    zone = ZoneInfo("America/New_York")
    for item in day.starts[1:]:  # le calcul suit la base des fuseaux
        before, after = (item.since - timedelta(seconds=1)).astimezone(zone), item.since.astimezone(zone)
        assert before.utcoffset() != after.utcoffset()
    assert (day.basis, day.price_source) == ("DECLARED_ASSUMPTION", SOURCE)
    with pytest.raises(ServerDayError, match="journée"):
        known_day("tokyo-9", price_source=SOURCE)


def test_a_free_hour_is_refused() -> None:
    free = new_york().model_copy(update={"starts": (DayStart(since=datetime(2024, 1, 1, tzinfo=UTC), utc_minute=0),)})
    with pytest.raises(ValueError, match="liste"):
        check_bars(daily(WINTER), symbol="TEST", timeframe="D1", server_day=free)


@pytest.mark.parametrize("origin", REAL_ORIGINS)
def test_only_simulated_bars_may_follow_a_declared_day(origin: DataOrigin) -> None:
    """La journée est une hypothèse : elle ne juge jamais une série venue d'un marché."""
    bars = [bar.model_copy(update={"data_origin": origin}) for bar in daily(WINTER)]
    for mixed in (bars, [*daily(WINTER, 3), bars[3]]):
        with pytest.raises(ValueError, match="SIMULATED"):
            check_bars(mixed, symbol="TEST", timeframe="D1", server_day=new_york())
    assert errors(bars) == [("MISALIGNED", 4)]


@pytest.mark.parametrize("origin", REAL_ORIGINS)
def test_only_a_simulated_dataset_may_declare_a_day(
    exported: tuple[DatasetCatalog, DatasetDescriptor, DatasetDescriptor], origin: DataOrigin
) -> None:
    _, _, descriptor = exported
    assert descriptor.generator is not None and "server_day" in descriptor.generator.parameters
    with pytest.raises(ValueError, match="un générateur décrit un jeu SIMULATED, et lui seul"):
        DatasetDescriptor.model_validate({**descriptor.model_dump(), "data_origin": origin})
    forged = descriptor.model_copy(update={"data_origin": origin})  # contrat contourné
    assert declared_day(forged) == UTC_MIDNIGHT


# --- export -----------------------------------------------------------------------------------------------------------


@pytest.fixture(
    scope="module",
    params=[datetime(2024, 10, 20, 21, tzinfo=UTC), datetime(2024, 2, 25, 22, tzinfo=UTC)],
    ids=["autumn", "spring"],
)
def exported(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> tuple[DatasetCatalog, DatasetDescriptor, DatasetDescriptor]:
    """Quatre semaines de M15 autour d'un changement d'heure de 2024, puis leur D1 : la journée de 25 heures en
    novembre, celle de 23 heures en mars."""
    catalog = DatasetCatalog(tmp_path_factory.mktemp("daily"))
    parameters = SimulationParameters(
        symbol="TEST",
        timeframe="M15",
        start=request.param,
        bars=4 * 480 + 8,
        initial_price=Decimal("1.10000"),
        digits=5,
        spread_points=9,
        regimes=(VolatilityRegime(label="calm", annual_volatility=0.08, mean_duration_bars=500),),
        session="new_york_17",
    )
    source, _ = generate_simulated(
        catalog, parameters, seed=5, dataset_id="sim-m15", version="1.0.0", title="M15 fictif", clock=FixedClock(NOW)
    )
    descriptor, _ = export_daily(
        catalog, source, day_id=NEW_YORK_17, dataset_id="sim-d1", version="1.0.0", clock=FixedClock(NOW)
    )
    return catalog, source, descriptor


def test_the_export_is_a_sound_dataset_that_names_its_source(
    exported: tuple[DatasetCatalog, DatasetDescriptor, DatasetDescriptor],
) -> None:
    catalog, source, descriptor = exported
    assert catalog.verify("sim-d1", "1.0.0") == []
    assert catalog.quality("sim-d1", "1.0.0").verdict == "PASS"
    assert (descriptor.data_origin, descriptor.timeframe) == (DataOrigin.SIMULATED, "D1")
    assert (descriptor.price_source, descriptor.account_ref) == (source.price_source, source.account_ref)
    generator = descriptor.generator
    assert generator is not None and source.generator is not None
    assert generator.generator == DAILY_GENERATOR != source.generator.generator
    assert generator.seed == source.generator.seed
    assert generator.parameters["source"] == {
        "dataset_id": "sim-m15",
        "version": "1.0.0",
        "content_sha256": source.content_sha256,
    }


def test_each_day_is_made_of_its_own_bars_and_the_unfinished_one_is_left_out(
    exported: tuple[DatasetCatalog, DatasetDescriptor, DatasetDescriptor],
) -> None:
    catalog, source, descriptor = exported
    until = datetime(2025, 1, 1, tzinfo=UTC)
    fine = reader(catalog, source).closed_bars("TEST", "M15", until=until, count=10_000)
    days = reader(catalog, descriptor).closed_bars("TEST", "D1", until=until, count=10_000)
    assert len(days) == 20  # quatre semaines de cinq journées ; les deux heures de la suivante sont écartées
    assert descriptor.period_end <= source.period_end
    for bar in days:
        members = [b for b in fine if bar.open_time_utc <= b.open_time_utc < bar.open_time_utc + DAY]
        assert len(members) == 96
        assert (bar.open, bar.close) == (members[0].open, members[-1].close)
        assert (bar.low, bar.high) == (min(b.low for b in members), max(b.high for b in members))


def test_the_opening_follows_new_york_across_the_clock_change(
    exported: tuple[DatasetCatalog, DatasetDescriptor, DatasetDescriptor],
) -> None:
    """L'heure UTC de l'ouverture change une fois ; à New York, toujours 17 h, du dimanche au jeudi."""
    catalog, _, descriptor = exported
    days = reader(catalog, descriptor).closed_bars("TEST", "D1", until=datetime(2025, 1, 1, tzinfo=UTC), count=100)
    assert {bar.open_time_utc.hour for bar in days} == {21, 22}
    local = [bar.open_time_utc.astimezone(ZoneInfo("America/New_York")) for bar in days]
    assert {moment.hour for moment in local} == {17}
    assert [moment.isoweekday() % 7 for moment in local] == [0, 1, 2, 3, 4] * 4


def test_a_daily_bar_ignores_everything_that_follows_its_day(
    exported: tuple[DatasetCatalog, DatasetDescriptor, DatasetDescriptor],
) -> None:
    """Couper la suite, ou la remplacer par des prix absurdes, ne change aucune journée déjà finie."""
    catalog, source, descriptor = exported
    until = datetime(2025, 1, 1, tzinfo=UTC)
    fine = reader(catalog, source).closed_bars("TEST", "M15", until=until, count=10_000)
    days = reader(catalog, descriptor).closed_bars("TEST", "D1", until=until, count=100)
    absurd = {name: Decimal("9") for name in ("open", "high", "low", "close")}
    for index, bar in enumerate(days):
        end = new_york().known_at(bar.open_time_utc)
        past = [b for b in fine if b.open_time_utc < end]
        after = [b.model_copy(update=absurd) for b in fine if b.open_time_utc >= end]
        for series in (past, [*past, *after]):
            formed = aggregate(BarSeries(series), "D1", new_york()).bars[: index + 1]
            assert [ohlc(b) for b in formed] == [ohlc(b) for b in days[: index + 1]]


def test_a_day_longer_than_24_hours_is_refused_and_a_shorter_one_waits(
    exported: tuple[DatasetCatalog, DatasetDescriptor, DatasetDescriptor],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Le marché simulé est fermé quand l'heure change : ici, des barres sans aucune fermeture couvrent ce jour-là.
    Celui de 25 heures serait lisible avant sa fin : refus, rien n'est écrit. Celui de 23 heures attend 24 heures."""
    catalog, source, _ = exported
    fine = reader(catalog, source).closed_bars("TEST", "M15", until=datetime(2025, 1, 1, tzinfo=UTC), count=10_000)
    quarter = timedelta(minutes=15)
    open_market = [
        b.model_copy(update={"open_time_utc": source.period_start + n * quarter}) for n, b in enumerate(fine)
    ]
    monkeypatch.setattr(daily_export, "load_dataset_bars", lambda *_, **__: open_market)

    def export() -> DatasetDescriptor:
        clock = FixedClock(NOW)
        return export_daily(catalog, source, day_id=NEW_YORK_17, dataset_id="sim-open", version="1.0.0", clock=clock)[0]

    if source.period_start.month == 10:  # automne
        with pytest.raises(LabDataError, match=r"2024-11-02T21:00.*plus de 24 heures"):
            export()
        assert not Path(catalog.version_dir("sim-open", "1.0.0")).exists()
        return
    short = datetime(2024, 3, 9, 22, tzinfo=UTC)
    days = reader(catalog, export())
    assert not [
        b
        for b in days.closed_bars("TEST", "D1", until=short + timedelta(hours=23), count=1)
        if b.open_time_utc == short
    ]
    (seen,) = days.closed_bars("TEST", "D1", until=short + DAY, count=1)
    assert seen.open_time_utc == short
    assert seen.close == [b for b in open_market if b.open_time_utc < short + timedelta(hours=23)][-1].close


def ohlc(bar: Bar) -> tuple[datetime, Decimal, Decimal, Decimal, Decimal]:
    return (bar.open_time_utc, bar.open, bar.high, bar.low, bar.close)


def reader(catalog: DatasetCatalog, descriptor: DatasetDescriptor) -> DatasetBars:
    assert descriptor.timeframe is not None
    return DatasetBars(
        {descriptor.timeframe: catalog.version_dir(descriptor.dataset_id, descriptor.version)}, FixedClock(NOW)
    )


def test_no_daily_bar_is_readable_before_the_end_of_its_day(
    exported: tuple[DatasetCatalog, DatasetDescriptor, DatasetDescriptor],
) -> None:
    """Le jour de 25 heures et celui de 23 tombent marché fermé : ouverture + 24 h est donc toujours la fin."""
    catalog, _, descriptor = exported
    bars = reader(catalog, descriptor)
    day = new_york()
    for bar in bars.closed_bars("TEST", "D1", until=datetime(2025, 1, 1, tzinfo=UTC), count=100):
        known = day.known_at(bar.open_time_utc)
        before = bars.closed_bars("TEST", "D1", until=known - timedelta(microseconds=1), count=1)
        assert not before or before[-1].open_time_utc < bar.open_time_utc
        assert bars.closed_bars("TEST", "D1", until=known, count=1)[-1] == bar


def test_the_shifted_series_shows_no_day_before_its_real_end(
    exported: tuple[DatasetCatalog, DatasetDescriptor, DatasetDescriptor],
) -> None:
    """Rejouée 156 semaines plus tard, une D1 n'apparaît qu'avec la dernière M15 qui la forme."""
    catalog, source, descriptor = exported
    shift = timedelta(weeks=156)
    shifted = ShiftedBars(reader(catalog, descriptor), 156)
    intraday = ShiftedBars(reader(catalog, source), 156)
    for bar in reader(catalog, descriptor).closed_bars("TEST", "D1", until=datetime(2025, 1, 1, tzinfo=UTC), count=100):
        end = bar.open_time_utc + DAY + shift
        (seen,) = shifted.closed_bars("TEST", "D1", until=end, count=1)
        (last,) = intraday.closed_bars("TEST", "M15", until=end, count=1)
        assert (seen.open_time_utc + DAY, seen.close) == (end, last.close)
        assert last.open_time_utc + timedelta(minutes=15) == end
        early = shifted.closed_bars("TEST", "D1", until=end - timedelta(microseconds=1), count=1)
        assert not early or early[-1].open_time_utc < seen.open_time_utc


def test_a_recheck_reads_the_day_in_the_descriptor(
    exported: tuple[DatasetCatalog, DatasetDescriptor, DatasetDescriptor], monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog, _, _ = exported
    monkeypatch.setattr(recheck, "CHECKER_VERSION", "9.9.9")
    report = recheck_dataset(catalog, "sim-d1", "1.0.0", clock=FixedClock(NOW))
    assert report.verdict == "PASS"
    assert [f.severity for f in report.findings if f.check == "MISALIGNED"] == ["INFO"]


@pytest.mark.parametrize("change", ["absent", "unknown", "altered"])
def test_a_missing_or_unknown_day_falls_back_to_midnight_utc(
    exported: tuple[DatasetCatalog, DatasetDescriptor, DatasetDescriptor], change: str
) -> None:
    _, source, descriptor = exported
    assert not declared_day(descriptor).is_default
    assert declared_day(source).is_default
    generator = descriptor.generator
    assert generator is not None
    parameters = dict(generator.parameters)
    declared = parameters.pop("server_day")
    assert isinstance(declared, dict)
    if change == "unknown":
        parameters["server_day"] = {**declared, "id": "tokyo-9"}
    elif change == "altered":
        parameters["server_day"] = {**declared, "sha256": "0" * 64}
    broken = descriptor.model_copy(update={"generator": generator.model_copy(update={"parameters": parameters})})
    assert declared_day(broken) == UTC_MIDNIGHT


def test_only_a_simulated_intraday_dataset_is_exported(
    exported: tuple[DatasetCatalog, DatasetDescriptor, DatasetDescriptor],
) -> None:
    catalog, source, descriptor = exported
    options: dict[str, Any] = {"day_id": NEW_YORK_17, "dataset_id": "sim-x", "version": "1.0.0"}
    real = [source.model_copy(update={"data_origin": origin}) for origin in REAL_ORIGINS]
    for refused in (*real, descriptor):
        with pytest.raises(LabDataError):
            export_daily(catalog, refused, clock=FixedClock(NOW), **options)
    assert not catalog.exists("sim-x", "1.0.0")
    assert not Path(catalog.version_dir("sim-x", "1.0.0")).exists()
