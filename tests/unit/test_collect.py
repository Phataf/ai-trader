"""Collecte incrémentale (jalon 1.5) sur le FakeBroker : relève, reprise après coupure, historique borné, trous,
qualité, réglages et démarrage.

Toutes les données sont **fictives** (``SIMULATED``) et écrites dans une racine de SIMULATION marquée. Le FakeBroker
tourne sans décalage d'horloge (valeurs brutes = UTC), ce qui isole la collecte de la normalisation des horodatages,
testée à part.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.fake_broker_support import LOGIN, PASSWORD, SERVER, account, fx_symbol
from traderia.collect.collector import CollectionRefusedError, Collector, split
from traderia.collect.coverage import CoverageLedger, Window, merge, subtract
from traderia.collect.gaps import GapKind, UnknownHours, bar_gaps
from traderia.collect.quality import daily_report
from traderia.collect.settings import CollectionSettings, load_collection_settings
from traderia.collect.startup import CollectorStartupRefusedError, open_collection_store
from traderia.core.contracts.enums import DataOrigin, TradingMode
from traderia.core.contracts.market import Timeframe
from traderia.core.ports import BrokerDisconnectedError, FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.mt5 import translate
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.timestamps import TimestampConvention, TimestampNormalizer
from traderia.storage.disk import DiskGuard, DiskSpaceError, DiskUsage, measure
from traderia.storage.market import MarketStore, MarketStoreEnvironmentError, initialize_root

pytestmark = pytest.mark.unit

T0 = datetime(2027, 1, 5, 10, 0, tzinfo=UTC)  # un mardi
FX = "TESTFX"
SIM = DataOrigin.SIMULATED
ACCOUNT = "xm-demo-test"
REPO = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Attested:
    rows: tuple[Any, ...]
    receipt: None = None


@dataclass(frozen=True)
class Source:
    data_origin: DataOrigin = SIM


class FakeFeed:
    """Source ``SIMULATED`` lue directement sur le FakeBroker (le chemin par le service est testé plus bas)."""

    def __init__(self, broker: FakeBroker) -> None:
        self.broker = broker
        self.normalizer = TimestampNormalizer(ACCOUNT, TimestampConvention.UTC)
        self.reads = 0

    @property
    def data_origin(self) -> DataOrigin:
        return SIM

    @property
    def account_ref(self) -> str:
        return ACCOUNT

    def _common(self) -> dict[str, Any]:
        return dict(source=Source(), mode=TradingMode.DEMO, account_ref=ACCOUNT, normalizer=self.normalizer)

    def ticks(self, symbol: str, start: datetime, end: datetime) -> Attested:
        self.reads += 1
        start_msc = int(start.timestamp() * 1000)
        end_msc = int(end.timestamp() * 1000)
        columns = self.broker.ticks_range(symbol, start_msc, end_msc)
        return Attested(translate.ticks(columns, symbol=symbol, **self._common()))

    def bars(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> Attested:
        self.reads += 1
        columns = self.broker.bars_range(symbol, timeframe, int(start.timestamp()), int(end.timestamp()))
        return Attested(translate.bars(columns, symbol=symbol, timeframe=timeframe, **self._common()))


def settings(tmp_path: Path, **over: Any) -> CollectionSettings:
    base: dict[str, Any] = {
        "account_ref": ACCOUNT,
        "operational_root": str(tmp_path / "ops"),
        "simulation_root": str(tmp_path / "sim"),
        "universe": {"active_phase": "PILOT", "symbols": [FX]},
    }
    base.update(over)
    return CollectionSettings.model_validate(base)


@dataclass
class Rig:
    clock: FixedClock
    broker: FakeBroker
    feed: FakeFeed
    store: MarketStore
    ledger: CoverageLedger
    collector: Collector
    settings: CollectionSettings

    def quote(self, bid: str, *, at: datetime | None = None) -> None:
        stamp = None if at is None else int(at.timestamp() * 1000)
        self.broker.push_tick(FX, Decimal(bid), Decimal(bid) + Decimal("0.0002"), time_msc=stamp)

    def run_minutes(self, minutes: int, *, every_seconds: int = 15) -> None:
        """Le marché cote toutes les ``every_seconds`` ; la collecte relève à chaque pas."""
        for _ in range(minutes * 60 // every_seconds):
            self.clock.advance(every_seconds)
            self.quote("1.1000")
            self.collector.step()


def rig(tmp_path: Path, **over: Any) -> Rig:
    clock = FixedClock(T0)
    broker = FakeBroker(clock=clock, account=account(), symbols=(fx_symbol(),), server_offset_seconds=0)
    broker.connect(LOGIN, SERVER, PASSWORD)
    config = settings(tmp_path, **over)
    initialize_root(config.simulation_root, EnvironmentKind.SIMULATION, clock)
    store, ledger = open_collection_store(
        config, database_kind=EnvironmentKind.SIMULATION, source_origin=SIM, clock=clock, receipts=None
    )
    feed = FakeFeed(broker)
    return Rig(clock, broker, feed, store, ledger, Collector(feed, store, ledger, config, clock), config)


# ------------------------------------------------------------------------------------------------- relève


def test_polling_reads_increments_and_writes_each_tick_once(tmp_path: Path) -> None:
    r = rig(tmp_path)
    r.run_minutes(5)
    ticks = r.store.as_of("ticks", r.clock.now(), origins=[SIM])
    assert ticks.num_rows == 20 - 1  # le dernier tick est dans le délai de relève (``tick_lag_seconds``)
    assert len(set(ticks.column("time_msc").to_pylist())) == ticks.num_rows
    windows = r.ledger.windows(ACCOUNT, FX, "ticks")
    assert len(windows) == 1  # couverture continue, recouvrements compris
    bars = r.store.as_of("bars", r.clock.now(), origins=[SIM])
    assert 3 <= bars.num_rows <= 5  # barres closes seulement
    assert set(bars.column("acquisition").to_pylist()) == {"LIVE"}


def test_distinct_ticks_in_the_same_millisecond_survive_collection(tmp_path: Path) -> None:
    r = rig(tmp_path)
    r.collector.step()  # première relève : établit la frontière
    moment = T0 + timedelta(seconds=3)
    for bid in ("1.1000", "1.1001", "1.1000"):
        r.quote(bid, at=moment)
    r.clock.advance(20)
    r.collector.step()
    r.clock.advance(20)
    r.collector.step()  # relecture recouvrante : aucun doublon, aucun tick perdu
    ticks = r.store.as_of("ticks", r.clock.now(), origins=[SIM])
    assert ticks.column("seq_in_msc").to_pylist() == [0, 1, 2]


def test_ten_minutes_of_disconnection_are_caught_up_without_collection_gap(tmp_path: Path) -> None:
    r = rig(tmp_path)
    r.run_minutes(3)
    r.broker.lose_terminal()
    for _ in range(40):  # 10 minutes : le marché cote, la source est injoignable
        r.clock.advance(15)
        r.quote("1.1005")
        report = r.collector.step()
        assert report.unavailable == "BrokerDisconnectedError" and not report.reads
    r.broker.connect(LOGIN, SERVER, PASSWORD)
    r.run_minutes(2)
    start = T0 + timedelta(minutes=1)
    span = Window(start, r.clock.now().replace(second=0, microsecond=0) - timedelta(minutes=1))
    gaps = bar_gaps(r.store, r.ledger, origin=SIM, account_ref=ACCOUNT, symbol=FX, span=span, hours=UnknownHours())
    assert gaps == []  # ni trou de collecte, ni minute manquante
    assert r.ledger.uncovered(ACCOUNT, FX, "ticks", Window(T0 + timedelta(seconds=30), span.end)) == []
    ticks = r.store.as_of("ticks", r.clock.now(), origins=[SIM]).num_rows
    assert ticks == (3 + 10 + 2) * 4 - 1


def test_a_long_outage_is_caught_up_in_bounded_batches(tmp_path: Path) -> None:
    r = rig(tmp_path, poll={"max_catchup_batches": 2}, backfill={"max_bar_batch_minutes": 30})
    r.run_minutes(1)
    r.clock.advance(3 * 3600)  # trois heures sans relève
    r.quote("1.1000")
    first = [o for o in r.collector.poll(FX, "bars-M1")]
    assert len(first) == 2 and all(o.acquisition == "BACKFILL" for o in first)
    assert first[0].window.start < first[1].window.start  # du plus ancien au plus récent : la frontière avance


def test_a_symbol_outside_the_active_phase_is_refused(tmp_path: Path) -> None:
    r = rig(tmp_path, universe={"active_phase": "PILOT", "symbols": [FX, "B", "C", "D"]})
    assert r.settings.universe.active == (FX, "B", "C")
    with pytest.raises(CollectionRefusedError, match="hors de la phase PILOT"):
        r.collector.poll("D", "ticks")
    extended = settings(tmp_path, universe={"active_phase": "EXTENDED", "symbols": [FX, "B", "C", "D", "E", "F", "G"]})
    assert extended.universe.active == (FX, "B", "C", "D", "E", "F")
    full = settings(tmp_path, universe={"active_phase": "FULL", "symbols": [FX, "B"]})
    assert full.universe.active == (FX, "B")


def test_an_unavailable_source_stops_the_step_and_records_nothing(tmp_path: Path) -> None:
    r = rig(tmp_path)
    r.broker.lose_terminal()
    r.clock.advance(30)
    assert r.collector.step().unavailable == "BrokerDisconnectedError"
    assert r.ledger.windows(ACCOUNT, FX, "ticks") == []
    with pytest.raises(BrokerDisconnectedError):
        r.collector.poll(FX, "ticks")


def test_an_unknown_symbol_does_not_stop_the_others(tmp_path: Path) -> None:
    r = rig(tmp_path, universe={"active_phase": "PILOT", "symbols": ["RENAMED", FX]})
    r.clock.advance(30)
    r.quote("1.1000")
    r.clock.advance(5)
    report = r.collector.step()
    assert report.symbol_errors == {"RENAMED": "BrokerSymbolError"} and report.unavailable is None
    assert {o.symbol for o in report.reads} == {FX}


# --------------------------------------------------------------------------------------------- historique


def test_history_is_disabled_by_default(tmp_path: Path) -> None:
    with pytest.raises(CollectionRefusedError, match="désactivé"):
        rig(tmp_path).collector.backfill(FX, "bars-M1")


def test_history_fills_only_uncovered_windows_in_bounded_batches_and_is_never_shown_as_known(
    tmp_path: Path,
) -> None:
    r = rig(
        tmp_path,
        backfill={"enabled": True, "bars_m1_days": 1, "max_bar_batch_minutes": 60, "max_batches_per_run": 3},
    )
    for minute in range(0, 6 * 60, 7):  # six heures d'historique dans le courtier
        r.quote("1.1000", at=T0 - timedelta(hours=6) + timedelta(minutes=minute, seconds=5))
    r.clock.advance(60)
    r.collector.poll(FX, "bars-M1")  # relève courante : la dernière minute seulement
    outcomes = r.collector.backfill(FX, "bars-M1")
    assert len(outcomes) == 3 and all(o.acquisition == "BACKFILL" for o in outcomes)
    assert outcomes[0].window.end > outcomes[-1].window.end  # du plus récent au plus ancien
    assert all(o.window.end - o.window.start <= timedelta(minutes=60) for o in outcomes)
    again = r.collector.backfill(FX, "bars-M1")
    assert {o.window for o in again}.isdisjoint({o.window for o in outcomes})  # jamais relu
    before = T0 - timedelta(hours=1)
    assert r.store.as_of("bars", before, origins=[SIM]).num_rows > 0  # reconstitution d'un backtest
    assert r.store.as_of("bars", before, origins=[SIM], basis="ingested").num_rows == 0  # le système ne l'avait pas


# ------------------------------------------------------------------------------------- trous et qualité


class Hours:
    """Fermé de 10:10 à 10:20 UTC, ouvert sinon."""

    def is_open(self, symbol: str, minute: datetime) -> bool | None:
        return not (T0 + timedelta(minutes=10) <= minute < T0 + timedelta(minutes=20))


def test_gaps_are_classified_collection_market_closed_source_or_unclassified(tmp_path: Path) -> None:
    r = rig(tmp_path)
    for minute in [*range(0, 8), *range(25, 30)]:
        r.quote("1.1000", at=T0 + timedelta(minutes=minute, seconds=1))
    r.clock.advance(31 * 60)
    covered = Window(T0, T0 + timedelta(minutes=30))
    rows = r.feed.bars(FX, "M1", covered.start, covered.end).rows
    r.store.write("bars", rows)
    r.ledger.record(ACCOUNT, FX, "bars-M1", covered, rows=len(rows), read_at=r.clock.now())
    span = Window(T0, T0 + timedelta(minutes=40))
    gaps = bar_gaps(r.store, r.ledger, origin=SIM, account_ref=ACCOUNT, symbol=FX, span=span, hours=Hours())
    summary = [(g.kind, g.minutes) for g in gaps]
    assert summary == [
        (GapKind.SOURCE, 2),  # 10:08-10:10, marché ouvert, rien coté
        (GapKind.MARKET_CLOSED, 10),
        (GapKind.SOURCE, 5),  # 10:20-10:25
        (GapKind.COLLECTION, 10),  # 10:30-10:40 jamais lu
    ]
    unknown = bar_gaps(r.store, r.ledger, origin=SIM, account_ref=ACCOUNT, symbol=FX, span=span, hours=UnknownHours())
    assert {g.kind for g in unknown} == {GapKind.UNCLASSIFIED, GapKind.COLLECTION}  # rien de présumé


def test_daily_quality_report_counts_and_names_its_origin(tmp_path: Path) -> None:
    r = rig(tmp_path)
    r.run_minutes(4)
    report = daily_report(
        r.store,
        r.ledger,
        day=date(2027, 1, 5),
        origin=SIM,
        account_ref=ACCOUNT,
        symbols=(FX,),
        hours=UnknownHours(),
        generated_at=r.clock.now(),
    )
    [quality] = report.symbols
    assert quality.ticks == 15 and quality.longest_tick_silence_seconds == 15.0
    assert quality.non_positive_spread_ticks == 0 and quality.bars >= 3
    assert quality.gap_minutes["COLLECTION"] > 0  # le reste du jour n'a pas été lu
    assert report.to_dict()["data_origin"] == "SIMULATED"


# ------------------------------------------------------------------------------- registre de couverture


def test_windows_merge_subtract_and_split() -> None:
    a, b = Window(T0, T0 + timedelta(minutes=5)), Window(T0 + timedelta(minutes=5), T0 + timedelta(minutes=9))
    assert merge([b, a]) == [Window(T0, T0 + timedelta(minutes=9))]
    span = Window(T0 - timedelta(minutes=1), T0 + timedelta(minutes=10))
    assert subtract(span, merge([a, b])) == [
        Window(span.start, T0),
        Window(T0 + timedelta(minutes=9), span.end),
    ]
    assert len(split(span, timedelta(minutes=5))) == 3
    with pytest.raises(ValueError, match="vide"):
        Window(T0, T0)


def test_a_truncated_ledger_line_is_ignored(tmp_path: Path) -> None:
    r = rig(tmp_path)
    window = Window(T0, T0 + timedelta(minutes=1))
    r.ledger.record(ACCOUNT, FX, "ticks", window, rows=1, read_at=T0)
    path = next((r.settings.simulation_root / "_coverage").rglob("ticks.jsonl"))
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"start": "2027-01-05T10:01')  # arrêt brutal au milieu d'une ligne
    assert r.ledger.windows(ACCOUNT, FX, "ticks") == [window]


def test_the_ledger_follows_the_root_rule(tmp_path: Path) -> None:
    r = rig(tmp_path)
    with pytest.raises(MarketStoreEnvironmentError, match="écrivable"):
        CoverageLedger(MarketStore(r.store.root, r.clock), SIM)
    with pytest.raises(MarketStoreEnvironmentError, match="EXTERNAL_HISTORICAL refusée"):
        CoverageLedger(r.store, DataOrigin.EXTERNAL_HISTORICAL)


# ------------------------------------------------------------------------------------ réglages et démarrage


def test_roots_must_be_distinct_and_never_nested(tmp_path: Path) -> None:
    for operational, simulation in (("a", "a"), ("a", "a/sim"), ("a/ops", "a")):
        with pytest.raises(ValueError, match="distinctes"):
            settings(tmp_path, operational_root=str(tmp_path / operational), simulation_root=str(tmp_path / simulation))


def test_the_example_configuration_loads_with_safe_defaults() -> None:
    config = load_collection_settings(REPO / "config" / "demo" / "collection.example.yaml")
    assert config.backfill.enabled is False  # aucune collecte volumineuse par défaut
    assert config.universe.active_phase == "PILOT" and len(config.universe.active) <= 3
    assert (config.poll.tick_poll_seconds, config.poll.bar_poll_seconds, config.min_free_gb) == (15, 60, 20)


def test_startup_refuses_any_mismatch_between_database_root_and_source(tmp_path: Path) -> None:
    clock = FixedClock(T0)
    config = settings(tmp_path)
    with pytest.raises(CollectorStartupRefusedError, match="sans marqueur"):
        open_collection_store(
            config, database_kind=EnvironmentKind.SIMULATION, source_origin=SIM, clock=clock, receipts=None
        )
    with pytest.raises(CollectorStartupRefusedError, match="incompatible"):
        open_collection_store(
            config, database_kind=EnvironmentKind.OPERATIONAL, source_origin=SIM, clock=clock, receipts=None
        )
    with pytest.raises(CollectorStartupRefusedError, match="incompatible"):  # un historique externe n'entre jamais
        open_collection_store(
            config,
            database_kind=EnvironmentKind.SIMULATION,
            source_origin=DataOrigin.EXTERNAL_HISTORICAL,
            clock=clock,
            receipts=None,
        )
    initialize_root(config.simulation_root, EnvironmentKind.OPERATIONAL, clock)  # racine de simulation mal marquée
    with pytest.raises(CollectorStartupRefusedError, match=r"racine .* OPERATIONAL ; base SIMULATION"):
        open_collection_store(
            config, database_kind=EnvironmentKind.SIMULATION, source_origin=SIM, clock=clock, receipts=None
        )
    config = settings(tmp_path, simulation_root=str(tmp_path / "sim2"))
    initialize_root(config.simulation_root, EnvironmentKind.SIMULATION, clock)
    store, _ = open_collection_store(
        config, database_kind=EnvironmentKind.SIMULATION, source_origin=SIM, clock=clock, receipts=None
    )
    assert store.kind is EnvironmentKind.SIMULATION and store.root == config.simulation_root


def test_the_collector_serves_only_the_configured_account(tmp_path: Path) -> None:
    r = rig(tmp_path)
    other = settings(tmp_path, account_ref="xm-demo-other")
    with pytest.raises(CollectionRefusedError, match="compte configuré"):
        Collector(r.feed, r.store, r.ledger, other, r.clock)


# ------------------------------------------------------------------------------------------- garde disque


def test_disk_guard_floor_needed_bytes_and_measure(tmp_path: Path) -> None:
    guard = DiskGuard(tmp_path / "absent" / "deeper", 100, usage=lambda _: DiskUsage(1000, 800, 200))
    assert guard.check() == 200
    assert guard.check(needed_bytes=100) == 200
    with pytest.raises(DiskSpaceError):
        guard.check(needed_bytes=101)
    with pytest.raises(ValueError, match="positif"):
        DiskGuard(tmp_path, 0)
    (tmp_path / "f.bin").write_bytes(b"x" * 10)
    assert measure(tmp_path) == 10 and measure(tmp_path / "none") == 0
    assert DiskGuard(tmp_path, 1).check() > 0  # vraie mesure du disque
