"""Données de marché Parquet et DuckDB : partitions, provenance, fusion, doublons, anticipation (jalon 1.2).

Toutes les données de ces tests sont **fictives** et portent ``data_origin = SIMULATED`` (ou
``EXTERNAL_HISTORICAL`` pour vérifier la séparation des provenances)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from traderia.core.contracts import DataOrigin
from traderia.core.contracts.market import Bar, SpreadSample, Tick
from traderia.core.ports import FixedClock
from traderia.storage.market import MarketStore, MarketStoreError, _segment

DAY = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
SIM = DataOrigin.SIMULATED


def tick(ms: int, bid: str = "2650.10", origin: DataOrigin = SIM, **over: Any) -> Tick:
    base: dict[str, Any] = dict(
        account_ref="sim-a",
        symbol="XAUUSD",
        time_msc=1_796_000_000_000 + ms,
        time_utc=DAY + timedelta(milliseconds=ms),
        bid=Decimal(bid),
        ask=Decimal(bid) + Decimal("0.25"),
        flags=6,
        data_origin=origin,
    )
    base.update(over)
    return Tick.model_validate(base)


def bar(minutes: int, timeframe: str = "M5") -> Bar:
    return Bar(
        account_ref="sim-a",
        symbol="XAUUSD",
        timeframe=timeframe,
        open_time_utc=DAY + timedelta(minutes=minutes),
        open=Decimal("2650.1"),
        high=Decimal("2652.3"),
        low=Decimal("2649.9"),
        close=Decimal("2651.0"),
        tick_volume=120,
        spread_points=18,
        data_origin=SIM,
    )


@pytest.fixture
def clock() -> FixedClock:
    return FixedClock(DAY + timedelta(hours=1))


@pytest.fixture
def store(tmp_path: Path, clock: FixedClock) -> MarketStore:
    return MarketStore(tmp_path / "market", clock)


def test_partitions_name_origin_account_symbol_and_day_and_decimals_stay_exact(store: MarketStore) -> None:
    files = store.write("ticks", [tick(0, "2650.1234567891"), tick(5)]).files
    assert len(files) == 1
    relative = files[0].relative_to(store.root).as_posix()
    assert relative.startswith("ticks/origin=SIMULATED/account=sim-a/symbol=XAUUSD/date=2026-12-07/part-")
    table = store.as_of("ticks", DAY + timedelta(hours=1), origins=[SIM])
    assert table.column("bid").to_pylist()[0] == Decimal("2650.1234567891")
    assert set(table.column("data_origin").to_pylist()) == {"SIMULATED"}


def test_a_bar_is_visible_only_after_its_close(store: MarketStore) -> None:
    store.write("bars", [bar(0)])
    open_time = DAY
    assert store.as_of("bars", open_time + timedelta(minutes=4, seconds=59), origins=[SIM]).num_rows == 0
    visible = store.as_of("bars", open_time + timedelta(minutes=5), origins=[SIM])
    assert visible.num_rows == 1
    assert visible.column("available_at").to_pylist()[0] == open_time + timedelta(minutes=5)


def test_ingested_basis_hides_what_was_not_yet_collected(store: MarketStore, clock: FixedClock) -> None:
    store.write("ticks", [tick(0)])  # collecté à DAY + 1 h
    at = DAY + timedelta(minutes=30)
    assert store.as_of("ticks", at, origins=[SIM]).num_rows == 1  # connu du marché
    assert store.as_of("ticks", at, origins=[SIM], basis="ingested").num_rows == 0  # pas encore collecté


def test_origins_must_be_named_and_are_never_mixed(store: MarketStore) -> None:
    store.write("ticks", [tick(0), tick(0, origin=DataOrigin.EXTERNAL_HISTORICAL, account_ref="ext-a")])
    at = DAY + timedelta(hours=1)
    with pytest.raises(MarketStoreError, match="nommer"):
        store.as_of("ticks", at, origins=[])
    only_external = store.as_of("ticks", at, origins=[DataOrigin.EXTERNAL_HISTORICAL])
    assert only_external.column("data_origin").to_pylist() == ["EXTERNAL_HISTORICAL"]


def test_real_account_data_and_too_fine_values_are_refused(store: MarketStore) -> None:
    with pytest.raises(MarketStoreError, match="réel"):
        store.write("ticks", [tick(0, origin=DataOrigin.XM_REAL)])
    with pytest.raises(Exception, match=r"(?i)rescal|precision|loss"):
        store.write("ticks", [tick(0, "2650.12345678912")])  # onze décimales : jamais arrondi
    with pytest.raises(MarketStoreError, match="contrat attendu"):
        store.write("bars", [tick(0)])


def test_recollected_duplicates_are_read_once_and_compaction_merges_closed_days(
    store: MarketStore, clock: FixedClock
) -> None:
    store.write("ticks", [tick(0), tick(5)])
    clock.advance(60)
    store.write("ticks", [tick(5), tick(9)])  # le tick 5 recollecté
    at = DAY + timedelta(hours=2)
    assert store.as_of("ticks", at, origins=[SIM]).num_rows == 3
    assert store.compact("ticks") == []  # jour en cours : jamais fusionné
    clock.advance(86_400)
    [result] = store.compact("ticks")
    assert (result.files_merged, result.rows_in, result.rows_out) == (2, 3, 3)  # doublon non réécrit (jalon 1.5)
    files = list(result.directory.glob("*.parquet"))
    assert len(files) == 1 and files[0].name.startswith("compact-")
    assert pq.read_metadata(files[0]).metadata[b"traderia.sources"].count(b"part-") == 2
    assert store.as_of("ticks", at, origins=[SIM]).num_rows == 3
    assert store.compact("ticks") == []  # rien de plus à fusionner
    first = store.as_of("ticks", at, origins=[SIM]).column("ingested_at").to_pylist()
    assert first[1] == DAY + timedelta(hours=1)  # la première collecte est gardée


def test_a_crash_during_compaction_leaves_readable_data(
    store: MarketStore, clock: FixedClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.write("ticks", [tick(0)])
    store.write("ticks", [tick(1)])
    clock.advance(86_400)

    def crash(self: Path, missing_ok: bool = False) -> None:
        raise OSError("arrêt brutal")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", crash)
        with pytest.raises(OSError, match="arrêt brutal"):
            store.compact("ticks")
    at = DAY + timedelta(hours=1)
    assert store.as_of("ticks", at, origins=[SIM]).num_rows == 2  # doublons écartés à la lecture
    [result] = store.compact("ticks")  # la fusion suivante nettoie
    assert result.rows_out == 2 and len(list(result.directory.glob("*.parquet"))) == 1


def test_spreads_and_empty_views(store: MarketStore) -> None:
    with store.connect() as connection:
        assert connection.execute("SELECT count(*) FROM bars").fetchone() == (0,)
    sample = SpreadSample(
        account_ref="sim-a",
        symbol="XAUUSD",
        sampled_at=DAY,
        bid=Decimal("2650.1"),
        ask=Decimal("2650.35"),
        spread_points=25,
        data_origin=SIM,
    )
    store.write("spreads", [sample, sample])
    assert store.as_of("spreads", DAY, origins=[SIM]).num_rows == 1


def test_path_segments_cannot_escape_the_store() -> None:
    for bad in ("..", "a/b", "a\\b", "", "x:y"):
        with pytest.raises(MarketStoreError):
            _segment(bad)
