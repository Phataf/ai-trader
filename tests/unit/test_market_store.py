"""Données de marché Parquet et DuckDB : partitions, provenance, fusion, doublons, anticipation (jalon 1.2).

Toutes les données de ces tests sont **fictives** et portent ``data_origin = SIMULATED`` (ou
``EXTERNAL_HISTORICAL`` pour vérifier la séparation des provenances)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from structlog.testing import capture_logs

from traderia.core.contracts import DataOrigin
from traderia.core.contracts.market import Bar, SpreadSample, Tick
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.storage.disk import DiskGuard, DiskSpaceError, DiskUsage
from traderia.storage.market import (
    MARKER,
    SPECS,
    MarketStore,
    MarketStoreEnvironmentError,
    MarketStoreError,
    _segment,
    initialize_root,
    read_root_kind,
)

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
    initialize_root(tmp_path / "market", EnvironmentKind.SIMULATION, clock)
    return MarketStore(tmp_path / "market", clock, kind=EnvironmentKind.SIMULATION)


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


def test_origins_must_be_named_and_are_never_mixed(store: MarketStore, clock: FixedClock) -> None:
    store.write("ticks", [tick(0)])
    # un fichier d'une autre provenance déposé à côté (lecture seule : aucune écriture ne l'accepterait ici)
    external = (
        store.root / "ticks/origin=EXTERNAL_HISTORICAL/account=ext-a/symbol=XAUUSD/date=2026-12-07/part-x.parquet"
    )
    external.parent.mkdir(parents=True)
    row = SPECS["ticks"].row(tick(0, account_ref="ext-a")) | {
        "seq_in_msc": 0,
        "data_origin": "EXTERNAL_HISTORICAL",
        "available_at": DAY,
        "ingested_at": DAY,
    }
    pq.write_table(pa.Table.from_pylist([row], schema=SPECS["ticks"].schema), external)
    reader = MarketStore(store.root, clock)  # sans type : lecture seule
    at = DAY + timedelta(hours=1)
    with pytest.raises(MarketStoreError, match="nommer"):
        reader.as_of("ticks", at, origins=[])
    only_external = reader.as_of("ticks", at, origins=[DataOrigin.EXTERNAL_HISTORICAL])
    assert only_external.column("data_origin").to_pylist() == ["EXTERNAL_HISTORICAL"]
    assert reader.as_of("ticks", at, origins=[SIM]).column("data_origin").to_pylist() == ["SIMULATED"]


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


# --- jalon 1.5 : conflits, ticks de même milliseconde, instants distincts -------------------------------------------


def bar_m1(minutes: int, close: str = "2651.0") -> Bar:
    return Bar(
        account_ref="sim-a",
        symbol="XAUUSD",
        timeframe="M1",
        open_time_utc=DAY + timedelta(minutes=minutes),
        open=Decimal("2650.1"),
        high=Decimal("2652.3"),
        low=Decimal("2649.9"),
        close=Decimal(close),
        tick_volume=12,
        spread_points=18,
        data_origin=SIM,
    )


def test_a_conflict_never_overwrites_and_valid_rows_are_still_written(store: MarketStore, clock: FixedClock) -> None:
    store.write("bars", [bar_m1(0), bar_m1(1)])
    clock.advance(60)
    with capture_logs() as logs:
        result = store.write("bars", [bar_m1(1, close="2650.5"), bar_m1(2)])  # minute 1 révisée, minute 2 nouvelle
    assert (result.written, result.duplicates, len(result.conflicts)) == (1, 0, 1)
    [conflict] = result.conflicts
    assert dict(conflict.key)["open_time_utc"].startswith("2026-12-07 09:01")
    assert conflict.existing_sha256 != conflict.proposed_sha256 and not conflict.within_batch
    closes = store.as_of("bars", DAY + timedelta(hours=3), origins=[SIM]).column("close").to_pylist()
    assert closes == [Decimal("2651.0"), Decimal("2651.0"), Decimal("2651.0")]  # première version conservée
    [entry] = [e for e in logs if e["event"] == "market_conflict"]
    assert entry["log_level"] == "warning" and entry["existing_sha256"] == conflict.existing_sha256
    assert "2650.5" not in repr(entry)  # clé et empreintes, jamais les valeurs


def test_a_conflict_inside_one_batch_keeps_the_first_occurrence(store: MarketStore) -> None:
    result = store.write("bars", [bar_m1(0), bar_m1(0, close="2650.5"), bar_m1(0)])
    assert (result.written, result.duplicates, len(result.conflicts)) == (1, 1, 1)
    assert result.conflicts[0].within_batch
    assert store.as_of("bars", DAY + timedelta(hours=1), origins=[SIM]).column("close").to_pylist() == [
        Decimal("2651.0")
    ]


def test_rewriting_the_same_rows_has_no_effect(store: MarketStore, clock: FixedClock) -> None:
    store.write("bars", [bar_m1(0), bar_m1(1)])
    clock.advance(60)
    again = store.write("bars", [bar_m1(0), bar_m1(1)])
    assert (again.written, again.duplicates, again.conflicts, again.files) == (0, 2, (), ())


def test_distinct_ticks_with_the_same_timestamp_are_all_kept(store: MarketStore, clock: FixedClock) -> None:
    same_ms = [tick(7, "2650.10"), tick(7, "2650.20"), tick(7, "2650.10")]  # trois ticks, même milliseconde
    assert store.write("ticks", same_ms).written == 3
    table = store.as_of("ticks", DAY + timedelta(hours=1), origins=[SIM])
    assert table.column("seq_in_msc").to_pylist() == [0, 1, 2]
    clock.advance(15)
    # relecture recouvrante depuis le début de la milliseconde, avec un quatrième tick arrivé ensuite
    later = store.write("ticks", [*same_ms, tick(7, "2650.30"), tick(8)])
    assert (later.written, later.duplicates, later.conflicts) == (2, 3, ())
    assert store.as_of("ticks", DAY + timedelta(hours=2), origins=[SIM]).num_rows == 5


def test_a_changed_tick_at_the_same_rank_is_a_conflict(store: MarketStore, clock: FixedClock) -> None:
    store.write("ticks", [tick(3, "2650.10")])
    clock.advance(15)
    result = store.write("ticks", [tick(3, "2650.40")])
    assert (result.written, len(result.conflicts)) == (0, 1)


def test_an_unclosed_bar_is_refused(store: MarketStore, clock: FixedClock) -> None:
    clock.advance(-3600 + 30)  # DAY + 30 s : la barre M1 de DAY n'est pas close
    with pytest.raises(MarketStoreError, match="avant d'être disponible"):
        store.write("bars", [bar_m1(0)])
    with pytest.raises(MarketStoreError, match="fuseau"):
        store.write("ticks", [tick(0)], received_at=datetime(2026, 12, 7, 9, 0))  # noqa: DTZ001 - refus attendu


def test_backfilled_history_is_never_shown_as_already_known(store: MarketStore, clock: FixedClock) -> None:
    clock.advance(86_400)  # téléchargée un jour après
    store.write("bars", [bar_m1(0)], acquisition="BACKFILL")
    at = DAY + timedelta(hours=2)
    assert store.as_of("bars", at, origins=[SIM]).num_rows == 1  # reconstitution d'un backtest : visible
    assert store.as_of("bars", at, origins=[SIM], basis="ingested").num_rows == 0  # le système ne l'avait pas
    with store.connect() as connection:
        row = connection.execute("SELECT available_at, received_at, ingested_at, usable_at, acquisition FROM bars")
        available, received, ingested, usable, acquisition = row.fetchone() or ()
    assert available == DAY + timedelta(minutes=1)
    assert received == ingested == usable == DAY + timedelta(days=1, hours=1)
    assert acquisition == "BACKFILL"


def test_files_written_before_milestone_1_5_stay_readable(store: MarketStore) -> None:
    legacy = store.root / "bars/origin=SIMULATED/account=sim-a/symbol=XAUUSD/tf=M1/date=2026-12-07/part-old.parquet"
    legacy.parent.mkdir(parents=True)
    fields = [f for f in SPECS["bars"].schema if f.name not in {"received_at", "acquisition"}]
    row = SPECS["bars"].row(bar_m1(0)) | {
        "data_origin": "SIMULATED",
        "available_at": DAY + timedelta(minutes=1),
        "ingested_at": DAY + timedelta(minutes=2),
    }
    pq.write_table(pa.Table.from_pylist([row], schema=pa.schema(fields)), legacy)
    table = store.as_of("bars", DAY + timedelta(hours=1), origins=[SIM], basis="ingested")
    assert table.num_rows == 1 and table.column("received_at").to_pylist() == [None]
    assert store.write("bars", [bar_m1(0)]).duplicates == 1  # l'ancienne version reste la première


# --- cloisonnement des racines et garde disque (exigence du propriétaire, 2026-12-07) -------------------------------


def test_a_writable_store_needs_an_explicit_marker_of_its_kind(tmp_path: Path, clock: FixedClock) -> None:
    root = tmp_path / "market"
    with pytest.raises(MarketStoreEnvironmentError, match="sans marqueur"):
        MarketStore(root, clock, kind=EnvironmentKind.SIMULATION)
    initialize_root(root, EnvironmentKind.SIMULATION, clock)
    assert read_root_kind(root) is EnvironmentKind.SIMULATION
    assert initialize_root(root, EnvironmentKind.SIMULATION, clock) is EnvironmentKind.SIMULATION  # sans effet
    with pytest.raises(MarketStoreEnvironmentError, match="jamais OPERATIONAL"):
        initialize_root(root, EnvironmentKind.OPERATIONAL, clock)
    with pytest.raises(MarketStoreEnvironmentError, match="magasin déclaré OPERATIONAL"):
        MarketStore(root, clock, kind=EnvironmentKind.OPERATIONAL)


def test_a_root_with_unmarked_data_is_never_initialized(tmp_path: Path, clock: FixedClock) -> None:
    root = tmp_path / "market"
    (root / "ticks").mkdir(parents=True)
    with pytest.raises(MarketStoreEnvironmentError, match="sans marqueur"):
        initialize_root(root, EnvironmentKind.OPERATIONAL, clock)


def test_an_altered_or_removed_marker_is_refused(store: MarketStore, clock: FixedClock) -> None:
    marker = store.root / MARKER
    marker.write_text(marker.read_text(encoding="utf-8").replace("SIMULATION", "OPERATIONAL"), encoding="utf-8")
    with pytest.raises(MarketStoreEnvironmentError, match="altéré"):
        store.write("ticks", [tick(0)])
    marker.unlink()
    with pytest.raises(MarketStoreEnvironmentError, match="absent ou modifié"):
        store.write("ticks", [tick(0)])
    marker.write_text("{", encoding="utf-8")
    with pytest.raises(MarketStoreEnvironmentError, match="illisible"):
        MarketStore(store.root, clock, kind=EnvironmentKind.SIMULATION)


def test_each_kind_accepts_only_its_origins(tmp_path: Path, clock: FixedClock, store: MarketStore) -> None:
    with pytest.raises(MarketStoreEnvironmentError, match="EXTERNAL_HISTORICAL refusée"):
        store.write("ticks", [tick(0, origin=DataOrigin.EXTERNAL_HISTORICAL)])
    initialize_root(tmp_path / "ops", EnvironmentKind.OPERATIONAL, clock)
    operational = MarketStore(tmp_path / "ops", clock, kind=EnvironmentKind.OPERATIONAL)
    with pytest.raises(MarketStoreEnvironmentError, match="SIMULATED refusée dans une racine OPERATIONAL"):
        operational.write("ticks", [tick(0)])
    with pytest.raises(MarketStoreEnvironmentError, match="EXTERNAL_HISTORICAL refusée"):
        operational.write("bars", [bar_m1(0).model_copy(update={"data_origin": DataOrigin.EXTERNAL_HISTORICAL})])
    assert not list((tmp_path / "ops").rglob("*.parquet"))


def test_a_store_without_kind_is_read_only(store: MarketStore, clock: FixedClock) -> None:
    store.write("ticks", [tick(0)])
    reader = MarketStore(store.root, clock)
    assert reader.as_of("ticks", DAY + timedelta(hours=1), origins=[SIM]).num_rows == 1
    with pytest.raises(MarketStoreEnvironmentError, match="lecture seule"):
        reader.write("ticks", [tick(1)])
    with pytest.raises(MarketStoreEnvironmentError, match="lecture seule"):
        reader.compact("ticks")


def test_the_disk_guard_reserves_the_estimated_size_of_the_next_batch(tmp_path: Path, clock: FixedClock) -> None:
    root = tmp_path / "market"
    initialize_root(root, EnvironmentKind.SIMULATION, clock)
    floor = 5 * 1024**3
    free = {"bytes": floor + 1024**2}  # 1 Mio au-dessus du plancher
    asked: list[int] = []

    def usage(_: Path) -> DiskUsage:
        return DiskUsage(0, 0, free["bytes"])

    class Recording(DiskGuard):
        def check(self, needed_bytes: int = 0) -> int:
            asked.append(needed_bytes)
            return super().check(needed_bytes)

    market = MarketStore(root, clock, kind=EnvironmentKind.SIMULATION, disk=Recording(root, floor, usage=usage))
    assert market.write("ticks", [tick(0)]).written == 1
    assert asked[-1] > 0  # le lot est estimé, pas seulement le plancher
    free["bytes"] = floor + asked[-1] - 1  # tout juste moins que le plancher plus le lot
    with pytest.raises(DiskSpaceError, match="plancher"):
        market.write("ticks", [tick(1)])
    big = [tick(i) for i in range(2, 20_002)]
    free["bytes"] = floor + 1024**2
    with pytest.raises(DiskSpaceError):  # un lot plus gros que la marge restante est refusé avant toute écriture
        market.write("ticks", big)
    assert asked[-1] > 1024**2
    assert len(list(root.rglob("*.parquet"))) == 1


def test_the_disk_floor_is_checked_before_writing_and_compacting(tmp_path: Path, clock: FixedClock) -> None:
    root = tmp_path / "market"
    initialize_root(root, EnvironmentKind.SIMULATION, clock)
    free = {"bytes": 10 * 1024**3}
    guard = DiskGuard(root, 5 * 1024**3, usage=lambda _: DiskUsage(0, 0, free["bytes"]))
    market = MarketStore(root, clock, kind=EnvironmentKind.SIMULATION, disk=guard)
    assert market.write("ticks", [tick(0)]).written == 1
    free["bytes"] = 4 * 1024**3
    with pytest.raises(DiskSpaceError, match="plancher"):
        market.write("ticks", [tick(1)])
    clock.advance(86_400)
    with pytest.raises(DiskSpaceError):
        market.compact("ticks")
    assert len(list(root.rglob("*.parquet"))) == 1  # rien d'écrit sous le plancher
    free["bytes"] = 5 * 1024**3 + 1
    with pytest.raises(DiskSpaceError):  # la fusion réserve la taille de ses sources en plus du plancher
        market.compact("ticks")
