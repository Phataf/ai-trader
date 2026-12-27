"""La collecte et l'heure du serveur : un refus se voit, n'arrête pas les autres flux et ne marque rien comme lu.

Le vrai collecteur lit ici par le vrai ``ConnectorFeed``. Une fenêtre doit tenir tout entière dans une même période
confirmée, hors des heures ambiguës : sur un trou, même entre deux périodes de même écart, une donnée peut manquer sans
bruit, et la couverture dirait « lu ». La relève lit donc ce qui est lisible, morceau par morceau ; le reste demeure
« non lu » dans le registre de couverture, jamais comblé.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, cast

import pytest

from tests.fake_broker_support import FX, GOLD, OFFSET_SECONDS, START
from tests.mt5_support import ACCOUNT_REF
from tests.unit.test_collect import SIM, settings
from tests.unit.test_mt5_clock_periods import measured, server_clock
from tests.unit.test_mt5_clock_readers import MINUTE, READS, DirectService, Read, feed_of, periods, priced
from traderia.collect.collector import Collector
from traderia.collect.coverage import CoverageLedger, Window
from traderia.collect.feed import MarketFeed
from traderia.collect.settings import STREAMS
from traderia.collect.startup import open_collection_store
from traderia.core.contracts import DataOrigin, TradingMode
from traderia.core.contracts.market import Bar, Tick, Timeframe
from traderia.core.ports import BrokerClockError, BrokerError, FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.feed import ConnectorFeed
from traderia.mt5.service import AttestedRows
from traderia.mt5.timestamps import ClockError, TimestampConvention, TimestampNormalizer
from traderia.storage.market import MarketStore, initialize_root

pytestmark = pytest.mark.unit

HOUR = timedelta(hours=1)
SECOND = timedelta(seconds=1)
NOW = START + 7 * HOUR
END = NOW - SECOND  # fin d'une relève de ticks : une seconde de délai
HOLE = Window(START + 4 * HOUR, START + 4 * HOUR + 5 * MINUTE)  # entre les deux périodes de ``periods``


class DeferredService(DirectService):
    """Comme le vrai service, rend l'échec d'une lecture par le résultat différé, jamais au moment de l'appel."""

    meanwhile: Callable[[], object] | None = None  # ce qui se passe pendant la lecture, avant la conversion

    def read_rows(self, *args: Any, **kwargs: Any) -> Future[AttestedRows[Any]]:
        if self.meanwhile is not None:
            self.meanwhile()
        try:
            return super().read_rows(*args, **kwargs)
        except ClockError as error:
            future: Future[AttestedRows[Any]] = Future()
            future.set_exception(error)
            return future


def deferred_feed(normalizer: TimestampNormalizer, broker: FakeBroker) -> tuple[ConnectorFeed, DeferredService]:
    service = DeferredService(broker)
    return ConnectorFeed(cast(Any, service), broker, normalizer, TradingMode.DEMO, ACCOUNT_REF), service


@dataclass
class Rig:
    clock: FixedClock
    store: MarketStore
    ledger: CoverageLedger
    collector: Collector
    service: DeferredService

    def unread(self, stream: Any, start: datetime, end: datetime) -> list[Window]:
        return self.ledger.uncovered(ACCOUNT_REF, FX, stream, Window(start, end))


@dataclass(frozen=True)
class Untimed:
    """Une source qui refuse ce qu'elle ne sait pas dater, sans dire ce qui reste lisible."""

    feed: ConnectorFeed

    @property
    def data_origin(self) -> DataOrigin:
        return self.feed.data_origin

    @property
    def account_ref(self) -> str:
        return self.feed.account_ref

    def ticks(self, symbol: str, start: datetime, end: datetime) -> AttestedRows[Tick]:
        return self.feed.ticks(symbol, start, end)

    def bars(self, symbol: str, timeframe: Timeframe, start: datetime, end: datetime) -> AttestedRows[Bar]:
        return self.feed.bars(symbol, timeframe, start, end)


@dataclass(frozen=True)
class StumblesOnce(Untimed):
    """L'heure devient douteuse pendant la première lecture de ticks, puis le doute est levé aussitôt."""

    refusals: list[Window] = field(default_factory=list)

    def ticks(self, symbol: str, start: datetime, end: datetime) -> AttestedRows[Tick]:
        if not self.refusals:
            self.refusals.append(Window(start, end))
            raise BrokerClockError("lignes lues mais non datées")
        return super().ticks(symbol, start, end)


@dataclass(frozen=True)
class CannotTellOnce(Untimed):
    """Une source qui échoue, la première fois, à dire même ce qui est lisible."""

    failures: list[Window] = field(default_factory=list)

    def readable(self, start: datetime, end: datetime) -> tuple[tuple[datetime, datetime], ...]:
        if not self.failures:
            self.failures.append(Window(start, end))
            raise BrokerClockError("morceaux lisibles inconnus")
        return self.feed.readable(start, end)


def collection(
    tmp_path: Path,
    normalizer: TimestampNormalizer,
    last_read: datetime | None,
    *,
    wrap: Callable[[ConnectorFeed], MarketFeed] | None = None,
    **over: Any,
) -> Rig:
    """Il est ``NOW``. TESTFX a été lu jusqu'à ``last_read`` ; TESTGOLD, jamais."""
    broker, clock = priced()
    clock.advance((7 * HOUR).total_seconds() - 10)
    broker.push_tick(FX, Decimal("1.08000"), Decimal("1.08010"))
    broker.push_tick(GOLD, Decimal("2000.00"), Decimal("2000.20"))
    clock.advance(10)
    config = settings(tmp_path, universe={"active_phase": "PILOT", "symbols": [FX, GOLD]}, **over)
    initialize_root(config.simulation_root, EnvironmentKind.SIMULATION, clock)
    store, ledger = open_collection_store(
        config, database_kind=EnvironmentKind.SIMULATION, source_origin=SIM, clock=clock, receipts=None
    )
    if last_read is not None:
        for stream in STREAMS:
            ledger.record(ACCOUNT_REF, FX, stream, Window(START, last_read), rows=0, read_at=clock.now())
    feed, service = deferred_feed(normalizer, broker)
    source = feed if wrap is None else wrap(feed)
    return Rig(clock, store, ledger, Collector(source, store, ledger, config, clock), service)


def after_a_rise() -> TimestampNormalizer:
    return periods(OFFSET_SECONDS - 3600, OFFSET_SECONDS)[0]


def after_a_fall() -> TimestampNormalizer:
    return periods(OFFSET_SECONDS, OFFSET_SECONDS - 3600)[0]


def timeline(*spans: tuple[int, int, int]) -> TimestampNormalizer:
    """Pour chaque ``(début, fin, variation)`` : une mesure toutes les dix minutes, bornes comprises, à l'écart du faux
    courtier plus ``variation`` secondes."""
    normalizer = server_clock()
    for first, last, change in spans:
        for minutes in range(first, last + 1, 10):
            normalizer.assess(measured(START + minutes * MINUTE, OFFSET_SECONDS + change))
    return normalizer


def in_doubt(change: int = 3600) -> TimestampNormalizer:
    """Mesures concordantes jusqu'à 6 h 50, puis une seule mesure discordante à 6 h 55 : la marge est perdue."""
    return timeline((0, 410, 0), (415, 415, change))


# --- la relève --------------------------------------------------------------------------------------------------------


def test_a_doubt_is_reported_for_each_stream_and_nothing_is_marked_as_read(tmp_path: Path) -> None:
    last_read = START + 6 * HOUR + 53 * MINUTE  # lu pendant la marge, avant la mesure discordante
    rig = collection(tmp_path, in_doubt(), last_read)
    report = rig.collector.step()
    assert set(report.time_refused) == {(symbol, stream) for symbol in (FX, GOLD) for stream in STREAMS}
    assert report.unavailable is None and report.symbol_errors == {} and report.reads == []
    assert [rig.ledger.frontier(ACCOUNT_REF, FX, stream) for stream in STREAMS] == [last_read, last_read]


def test_a_refused_stream_tries_again_at_its_own_pace(tmp_path: Path) -> None:
    """Un refus trouvé à la conversion coûte une requête : il ne se répète pas à chaque passage."""
    rig = collection(tmp_path, in_doubt(), START + 6 * HOUR + 53 * MINUTE)
    rig.collector.step()
    rig.clock.advance(1)
    assert not rig.collector.step().time_refused
    rig.clock.advance(15)
    assert set(rig.collector.step().time_refused) == {(FX, "ticks"), (GOLD, "ticks")}


def test_what_can_be_read_before_a_doubt_is_read_and_reported(tmp_path: Path) -> None:
    rig = collection(tmp_path, in_doubt(), START + 5 * HOUR + 30 * MINUTE)
    report = rig.collector.step()
    first = START + 5 * HOUR + 30 * MINUTE - 5 * SECOND  # recouvrement de 5 s, puis des lots d'une heure
    last_measure = START + 6 * HOUR + 50 * MINUTE
    kept = [read.window for read in report.reads if (read.symbol, read.stream) == (FX, "ticks")]
    assert kept == [Window(first, first + HOUR), Window(first + HOUR, last_measure)]
    assert (FX, "ticks") in report.time_refused
    assert rig.ledger.frontier(ACCOUNT_REF, FX, "ticks") == last_measure


def test_the_hour_before_a_doubt_downwards_is_read_once_the_doubt_is_lifted(tmp_path: Path) -> None:
    """Un écart discordant plus bas rend ambiguë la dernière heure avant lui. Levé par l'ancien écart, il la rend
    lisible : la frontière doit donc s'être arrêtée avant elle, sinon elle ne serait jamais reprise."""
    normalizer = in_doubt(-3600)
    rig = collection(tmp_path, normalizer, START + 5 * HOUR + 30 * MINUTE)
    rig.collector.step()
    assert [rig.ledger.frontier(ACCOUNT_REF, FX, stream) for stream in STREAMS] == [START + 350 * MINUTE] * 2
    rig.clock.advance(8 * 60)
    for minutes in (425, 427):
        normalizer.assess(measured(START + minutes * MINUTE, OFFSET_SECONDS))
    rig.collector.step()
    hole = Window(START + 410 * MINUTE, START + 425 * MINUTE)
    assert [rig.unread(stream, START, START + 426 * MINUTE) for stream in STREAMS] == [[hole], [hole]]


def test_a_catch_up_crosses_a_hole_once_and_leaves_it_unread(tmp_path: Path) -> None:
    rig = collection(tmp_path, after_a_rise(), START + 3 * HOUR + 50 * MINUTE)
    report = rig.collector.step()
    assert set(report.time_refused) == {(FX, stream) for stream in STREAMS}  # le trou est nommé
    assert report.unavailable is None and {read.symbol for read in report.reads} == {FX, GOLD}
    assert rig.ledger.frontier(ACCOUNT_REF, FX, "ticks") == END
    ticks = rig.store.as_of("ticks", rig.clock.now(), origins=[SIM])
    assert sorted(ticks.column("symbol").to_pylist()) == [FX, GOLD]
    rig.clock.advance(15)
    assert not rig.collector.step().time_refused  # la relève est passée ; le registre, lui, garde le trou
    assert [rig.unread(stream, START, START + 6 * HOUR) for stream in STREAMS] == [[HOLE], [HOLE]]


def test_the_overlap_of_a_crossed_hole_is_not_reported_again(tmp_path: Path) -> None:
    """Une période vient de s'ouvrir : le recouvrement retombe dans le trou déjà nommé et se coupe sans bruit."""
    normalizer = timeline((0, 400, -3600), (418, 418, 0))
    normalizer.assess(measured(START + 419 * MINUTE, OFFSET_SECONDS))
    rig = collection(tmp_path, normalizer, START + 390 * MINUTE, poll={"tick_overlap_seconds": 300})
    assert set(rig.collector.step().time_refused) == {(FX, stream) for stream in STREAMS}
    rig.clock.advance(60)
    again = rig.collector.step()
    assert not again.time_refused
    flows = {(symbol, stream) for symbol in (FX, GOLD) for stream in STREAMS}
    assert {(read.symbol, read.stream) for read in again.reads} == flows
    assert {read.window.start for read in again.reads} == {START + 418 * MINUTE}


def test_a_catch_up_leaves_the_ambiguous_hours_of_a_fall_unread(tmp_path: Path) -> None:
    """Baisse d'une heure : une heure est ambiguë de chaque côté du trou ; non écartée, elle bloquerait tout."""
    rig = collection(tmp_path, after_a_fall(), START + 2 * HOUR + 50 * MINUTE)
    rig.collector.step()
    ambiguous = Window(HOLE.start - HOUR, HOLE.end + HOUR)
    assert [rig.unread(stream, START, START + 6 * HOUR) for stream in STREAMS] == [[ambiguous], [ambiguous]]
    assert rig.ledger.frontier(ACCOUNT_REF, FX, "ticks") == END


def test_a_catch_up_of_one_batch_at_a_time_gets_past_a_hole(tmp_path: Path) -> None:
    """Le recouvrement avant le trou ne compte pas dans les lots permis : sinon la relève n'en sortirait jamais. Le trou
    est nommé au passage qui le franchit, pas avant."""
    rig = collection(tmp_path, after_a_rise(), START + 3 * HOUR + 30 * MINUTE, poll={"max_catchup_batches": 1})
    assert (FX, "ticks") not in rig.collector.step().time_refused
    assert rig.ledger.frontier(ACCOUNT_REF, FX, "ticks") == HOLE.start
    rig.clock.advance(15)
    assert rig.collector.step().time_refused[(FX, "ticks")] == [HOLE]
    assert rig.ledger.frontier(ACCOUNT_REF, FX, "ticks") == HOLE.end + HOUR


def test_a_doubt_that_opens_during_a_catch_up_stops_it_at_what_was_read(tmp_path: Path) -> None:
    """La source reste juge : le découpage date d'avant le doute, la lecture suivante est refusée et la frontière ne
    dépasse pas ce qui a été lu."""
    normalizer = timeline((0, 410, 0))
    rig = collection(tmp_path, normalizer, START + 330 * MINUTE)
    rig.service.meanwhile = lambda: normalizer.assess(measured(START + 418 * MINUTE, OFFSET_SECONDS + 3600))
    report = rig.collector.step()
    first = START + 330 * MINUTE - 5 * SECOND
    kept = [read.window for read in report.reads if (read.symbol, read.stream) == (FX, "ticks")]
    assert kept == [Window(first, first + HOUR)]
    assert report.time_refused[(FX, "ticks")] == [Window(first + HOUR, END)]
    assert rig.ledger.frontier(ACCOUNT_REF, FX, "ticks") == first + HOUR
    assert set(report.time_refused) == {(symbol, stream) for symbol in (FX, GOLD) for stream in STREAMS}


def test_nothing_is_read_after_a_refused_batch_until_it_is_read(tmp_path: Path) -> None:
    """Lire la suite avancerait la frontière au-delà du lot refusé : il ne serait jamais repris."""
    rig = collection(tmp_path, timeline((0, 410, 0)), START + 330 * MINUTE, wrap=StumblesOnce)
    report = rig.collector.step()
    assert report.time_refused == {(FX, "ticks"): [Window(START + 330 * MINUTE - 5 * SECOND, END)]}
    assert rig.ledger.frontier(ACCOUNT_REF, FX, "ticks") == START + 330 * MINUTE
    rig.clock.advance(15)
    assert not rig.collector.step().time_refused
    assert rig.unread("ticks", START, END) == []


def lose_the_terminal(rig: Rig, at_read: int) -> None:
    calls: list[int] = []

    def meanwhile() -> None:
        calls.append(1)
        if len(calls) == at_read:
            rig.service.broker.lose_terminal()

    rig.service.meanwhile = meanwhile


@pytest.mark.parametrize(
    ("at_read", "named", "frontier"),
    [
        pytest.param(2, {}, HOLE.start, id="before-it-is-crossed"),
        pytest.param(3, {(FX, "ticks"): [HOLE]}, HOLE.end + HOUR, id="once-it-is-crossed"),
    ],
)
def test_a_crossed_hole_is_named_even_if_an_outage_follows(
    tmp_path: Path, at_read: int, named: dict[Any, list[Window]], frontier: datetime
) -> None:
    """La relève suivante repart de la frontière et tient les trous d'avant pour déjà nommés : celui-ci ne le serait
    jamais. Pas encore franchi, il le sera au passage qui le franchira."""
    rig = collection(tmp_path, after_a_rise(), START + 3 * HOUR + 50 * MINUTE)
    lose_the_terminal(rig, at_read)
    report = rig.collector.step()
    assert report.unavailable is not None
    assert report.time_refused == named
    assert rig.ledger.frontier(ACCOUNT_REF, FX, "ticks") == frontier


def test_what_was_read_before_an_outage_stays_in_the_report(tmp_path: Path) -> None:
    rig = collection(tmp_path, timeline((0, 410, 0)), START + 330 * MINUTE)
    lose_the_terminal(rig, 2)
    report = rig.collector.step()
    assert report.unavailable is not None and not report.time_refused
    assert [(read.symbol, read.stream) for read in report.reads] == [(FX, "ticks")]
    assert rig.ledger.frontier(ACCOUNT_REF, FX, "ticks") == report.reads[0].window.end


def test_a_bar_is_read_whole_or_not_at_all(tmp_path: Path) -> None:
    """Périodes qui finissent et commencent au milieu d'une minute : un tick se lit dès la mesure, une barre non."""
    normalizer = timeline((0, 400, -3600))
    normalizer.assess(measured(START + 400 * MINUTE + 40 * SECOND, OFFSET_SECONDS - 3600))
    for seconds in (20, 90):
        normalizer.assess(measured(START + 415 * MINUTE + seconds * SECOND, OFFSET_SECONDS))
    rig = collection(tmp_path, normalizer, START + 390 * MINUTE)
    report = rig.collector.step()
    holes = {stream: report.time_refused[(FX, stream)] for stream in STREAMS}
    ticks = Window(START + 400 * MINUTE + 40 * SECOND, START + 415 * MINUTE + 20 * SECOND)
    assert holes == {"ticks": [ticks], "bars-M1": [Window(START + 400 * MINUTE, START + 416 * MINUTE)]}


def test_a_source_that_cannot_tell_what_is_readable_is_refused_whole(tmp_path: Path) -> None:
    last_read = START + 5 * HOUR + 30 * MINUTE
    rig = collection(tmp_path, in_doubt(), last_read, wrap=Untimed, poll={"tick_overlap_seconds": 0})
    report = rig.collector.step()
    assert set(report.time_refused) == {(symbol, stream) for symbol in (FX, GOLD) for stream in STREAMS}
    assert [(read.symbol, read.stream) for read in report.reads] == [(FX, "ticks")]  # la première heure, sûre
    assert report.time_refused[(FX, "ticks")] == [Window(last_read + HOUR, END)]
    assert rig.ledger.frontier(ACCOUNT_REF, FX, "bars-M1") == last_read


def test_a_source_that_fails_to_tell_what_is_readable_stops_no_other_stream(tmp_path: Path) -> None:
    last_read = START + 5 * HOUR
    rig = collection(tmp_path, after_a_rise(), last_read, wrap=CannotTellOnce)
    report = rig.collector.step()
    assert report.unavailable is None
    assert report.time_refused == {(FX, "ticks"): [Window(last_read, END)]}
    assert rig.ledger.frontier(ACCOUNT_REF, FX, "ticks") == last_read
    others = {(symbol, stream) for symbol in (FX, GOLD) for stream in STREAMS} - {(FX, "ticks")}
    assert {(read.symbol, read.stream) for read in report.reads} == others


def test_history_does_not_come_back_to_the_same_hole(tmp_path: Path) -> None:
    """Sept heures lisibles, quatre lots par passage : deux passages suffisent, et le trou ne revient pas."""
    history = {"enabled": True, "ticks_days": 1, "max_tick_batch_minutes": 60, "max_batches_per_run": 4}
    rig = collection(tmp_path, after_a_rise(), None, backfill=history)
    assert len(rig.collector.backfill(FX, "ticks")) == 4
    assert rig.unread("ticks", START + 3 * HOUR, END) == [HOLE]
    assert len(rig.collector.backfill(FX, "ticks")) == 3
    assert rig.unread("ticks", START, END) == [HOLE]
    assert rig.collector.backfill(FX, "ticks") == []


# --- ce qui est lisible -----------------------------------------------------------------------------------------------


def comes_back(normalizer: TimestampNormalizer, instant: datetime) -> bool:
    """Vrai si la valeur brute de cet instant se reconvertit, et vers lui."""
    try:
        return normalizer.to_utc(normalizer.to_raw(instant)) == instant
    except ClockError:
        return False


@pytest.mark.parametrize(
    ("spans", "minutes"),
    [
        pytest.param([(0, 240, -3600), (245, 485, 0)], 241 + 256, id="rise"),
        pytest.param([(0, 240, 0), (245, 485, -3600)], 181 + 196, id="fall"),
        pytest.param([(0, 240, 0), (245, 485, -1800)], 211 + 226, id="half-an-hour-fall"),
        pytest.param([(0, 40, 0), (45, 285, -3600)], 196, id="period-shorter-than-the-fall"),
        pytest.param([(0, 240, 0), (245, 275, -3600), (280, 520, 0)], 181 + 21 + 256, id="fall-soon-undone"),
        pytest.param([(0, 20, 0), (60, 80, 0)], 36 + 36, id="stop"),
        pytest.param([(0, 410, 0), (415, 415, 3600)], 411, id="doubt-upwards"),
        pytest.param([(0, 410, 0), (415, 415, -3600)], 351, id="doubt-downwards"),
    ],
)
def test_a_minute_is_readable_if_and_only_if_its_raw_value_comes_back_to_it(
    spans: list[tuple[int, int, int]], minutes: int
) -> None:
    """Le lisible se tire de la règle de conversion, jamais d'un « trou plus ou moins une heure » calculé à part."""
    normalizer = timeline(*spans)
    asked = [START + minute * MINUTE for minute in range(-60, 601)]
    expected = [instant for instant in asked if comes_back(normalizer, instant)]
    assert len(expected) == minutes
    pieces = normalizer.readable(asked[0], asked[-1])
    assert [instant for instant in asked if any(start <= instant <= end for start, end in pieces)] == expected


def test_an_account_declared_in_utc_is_readable_until_a_measure_contradicts_it() -> None:
    normalizer = TimestampNormalizer(ACCOUNT_REF, TimestampConvention.UTC)
    assert normalizer.readable(START, NOW) == ((START, NOW),)
    normalizer.assess(measured(START, 3600))
    assert normalizer.readable(START, NOW) == ()


def test_bounds_without_a_zone_are_an_error_of_the_port() -> None:
    feed, service = feed_of(after_a_rise(), priced()[0])
    with pytest.raises(BrokerClockError) as refused:
        feed.readable(START.replace(tzinfo=None), NOW)
    assert isinstance(refused.value.__cause__, ClockError)
    assert service.reads == []


# --- la source --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("read", READS)
def test_a_doubt_that_opens_during_the_read_is_an_error_of_the_port(read: Read) -> None:
    broker, clock = priced()
    clock.advance((25 * MINUTE).total_seconds())
    broker.push_tick(FX, Decimal("1.08000"), Decimal("1.08010"))
    normalizer = server_clock()
    for minutes in (0, 10, 20):
        normalizer.assess(measured(START + minutes * MINUTE, OFFSET_SECONDS))
    feed, service = deferred_feed(normalizer, broker)
    service.meanwhile = lambda: normalizer.assess(measured(START + 26 * MINUTE, OFFSET_SECONDS + 3600))
    with pytest.raises(BrokerError) as refused:
        read(feed, START + 24 * MINUTE, START + 26 * MINUTE)
    assert isinstance(refused.value.__cause__, ClockError)
    assert len(service.reads) == 1


@pytest.mark.parametrize("read", READS)
def test_a_window_of_ambiguous_hours_is_refused_unread(read: Read) -> None:
    feed, service = feed_of(after_a_fall(), priced()[0])
    with pytest.raises(BrokerError):
        read(feed, HOLE.start - 40 * MINUTE, HOLE.start - 20 * MINUTE)
    assert service.reads == []


@pytest.mark.parametrize("read", READS)
@pytest.mark.parametrize(
    ("isolated", "resumed"),
    [pytest.param(22, 24, id="after-a-doubt"), pytest.param(None, 60, id="after-a-stop")],
)
def test_a_window_over_a_silent_hole_is_refused_unread(read: Read, isolated: int | None, resumed: int) -> None:
    """Deux périodes de même écart, aucune donnée entre elles : rien ne dit que l'écart n'a pas changé dans le trou."""
    normalizer = server_clock()
    for minutes in (0, 10, 20):
        normalizer.assess(measured(START + minutes * MINUTE, OFFSET_SECONDS))
    if isolated is not None:
        normalizer.assess(measured(START + isolated * MINUTE, OFFSET_SECONDS + 3600))
    for minutes in (resumed, resumed + 2):
        normalizer.assess(measured(START + minutes * MINUTE, OFFSET_SECONDS))
    assert [change.offset_seconds for change in normalizer.history] == [OFFSET_SECONDS, OFFSET_SECONDS]
    feed, service = feed_of(normalizer, priced()[0])
    with pytest.raises(BrokerError):
        read(feed, START + 10 * MINUTE, START + (resumed + 1) * MINUTE)
    assert service.reads == []
