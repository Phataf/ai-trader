"""``DatasetBars`` : barres closes d'un jeu ``SIMULATED`` documenté, une version du catalogue par unité de temps, lues
sans rien importer du laboratoire (port ``BarSource``). Le descripteur dit la provenance ; il est revérifié, fichiers
compris, avant toute lecture. Jeux fictifs générés par le test."""

from __future__ import annotations

from datetime import UTC, timedelta
from pathlib import Path

import pytest

from tests.lab_backtest_support import CLOCK_START, MONDAY, SIM_SYMBOL, simulated_dataset
from tests.unit.test_lab_data import import_sample, sample_sources
from traderia.core.contracts import DataOrigin
from traderia.core.ports import FixedClock
from traderia.lab.data import DatasetCatalog
from traderia.storage.dataset_bars import DatasetBars, DatasetBarsError

pytestmark = pytest.mark.unit

M15 = timedelta(minutes=15)
CLOCK = FixedClock(CLOCK_START)


@pytest.fixture(scope="module")
def catalog(tmp_path_factory: pytest.TempPathFactory) -> DatasetCatalog:
    made = DatasetCatalog(Path(tmp_path_factory.mktemp("bars")) / "catalog")
    simulated_dataset(made, bars=200)
    simulated_dataset(made, bars=60, timeframe="H1", version="2.0.0")
    return made


def directory(catalog: DatasetCatalog, version: str = "1.0.0") -> Path:
    return catalog.version_dir("sim-backtest-fx", version)


def test_only_bars_closed_at_the_instant_are_returned_oldest_first(catalog: DatasetCatalog) -> None:
    feed = DatasetBars({"M15": directory(catalog)}, CLOCK)
    assert feed.data_origin is DataOrigin.SIMULATED
    until = MONDAY + 10 * M15
    bars = feed.closed_bars(SIM_SYMBOL, "M15", until=until, count=4)
    assert [b.open_time_utc for b in bars] == [until - M15 * n for n in (4, 3, 2, 1)]
    assert {b.data_origin for b in bars} == {DataOrigin.SIMULATED}
    assert {b.timeframe for b in bars} == {"M15"}
    just_before = feed.closed_bars(SIM_SYMBOL, "M15", until=until - timedelta(microseconds=1), count=4)
    assert just_before[-1].open_time_utc == until - 2 * M15


def test_fewer_bars_than_asked_is_said_by_their_count(catalog: DatasetCatalog) -> None:
    feed = DatasetBars({"M15": directory(catalog)}, CLOCK)
    assert len(feed.closed_bars(SIM_SYMBOL, "M15", until=MONDAY + 2 * M15, count=10)) == 2
    assert feed.closed_bars("UNKNOWN", "M15", until=MONDAY + 2 * M15, count=10) == ()


def test_each_unit_comes_from_its_own_dataset(catalog: DatasetCatalog) -> None:
    feed = DatasetBars({"M15": directory(catalog), "H1": directory(catalog, "2.0.0")}, CLOCK)
    (hour,) = feed.closed_bars(SIM_SYMBOL, "H1", until=MONDAY + timedelta(hours=1), count=1)
    assert (hour.timeframe, hour.open_time_utc) == ("H1", MONDAY)


def test_a_unit_without_a_dataset_or_of_another_unit_is_refused(catalog: DatasetCatalog) -> None:
    feed = DatasetBars({"M15": directory(catalog)}, CLOCK)
    with pytest.raises(DatasetBarsError, match="D1"):
        feed.closed_bars(SIM_SYMBOL, "D1", until=CLOCK_START, count=1)
    with pytest.raises(DatasetBarsError, match="H1"):
        DatasetBars({"H1": directory(catalog)}, CLOCK)
    with pytest.raises(DatasetBarsError, match="aucun jeu"):
        DatasetBars({}, CLOCK)


def test_a_dataset_that_is_not_simulated_is_refused(tmp_path: Path) -> None:
    """Historique externe (barres fictives passées par l'importeur) : refus à l'ouverture, avant toute barre."""
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor, _ = import_sample(tmp_path, catalog, sources=sample_sources(tmp_path))
    assert descriptor.data_origin is DataOrigin.EXTERNAL_HISTORICAL and descriptor.timeframe is not None
    with pytest.raises(DatasetBarsError, match="SIMULATED"):
        DatasetBars({descriptor.timeframe: catalog.version_dir(descriptor.dataset_id, descriptor.version)}, CLOCK)


@pytest.mark.parametrize("damage", ["altered", "missing", "unexpected", "no descriptor"])
def test_a_damaged_dataset_is_refused(tmp_path: Path, damage: str) -> None:
    catalog = DatasetCatalog(tmp_path / "catalog")
    simulated_dataset(catalog, bars=20)
    where = directory(catalog)
    first = next(path for path in sorted((where / "data").rglob("*.parquet")))
    if damage == "altered":
        first.write_bytes(first.read_bytes() + b"x")
    elif damage == "missing":
        first.rename(tmp_path / "moved.parquet")
    elif damage == "unexpected":
        (first.parent / "stray.parquet").write_bytes(first.read_bytes())
    else:
        (where / "dataset.json").rename(tmp_path / "moved.json")
    with pytest.raises(DatasetBarsError):
        DatasetBars({"M15": where}, CLOCK)


def test_an_instant_without_a_time_zone_is_refused(catalog: DatasetCatalog) -> None:
    feed = DatasetBars({"M15": directory(catalog)}, CLOCK)
    with pytest.raises(DatasetBarsError, match="UTC"):
        feed.closed_bars(SIM_SYMBOL, "M15", until=CLOCK_START.replace(tzinfo=None), count=1)
    assert MONDAY.tzinfo is UTC
