"""Sous la convention UTC, seule la simulation est lue : l'heure de tout autre compte se mesure.

La provenance est celle que la source déclare, jamais déduite du nom du compte ; absente ou inconnue, elle est refusée.
Un serveur vraiment en UTC se déclare à l'heure du serveur : deux mesures lui donnent un écart nul. Chaque refus précède
la conversion : rien n'est construit ici sous une autre étiquette que ``SIMULATED``, aucun terminal n'est ouvert.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Any, Final, cast

import pytest

from tests.fake_broker_support import FX, OFFSET_SECONDS, START, START_SERVER_S
from tests.mt5_support import ACCOUNT_REF
from tests.unit.test_mt5_clock_periods import measured, server_clock
from tests.unit.test_mt5_clock_readers import MINUTE, NOTHING, READS, DirectService, Read, priced
from tests.unit.test_mt5_translate import deal
from traderia.core.contracts import DataOrigin, Side, TradingMode
from traderia.core.contracts.enums import XM_ORIGINS
from traderia.core.ids import uuid7
from traderia.core.ports import BrokerClockError, BrokerConnectionError
from traderia.core.provenance import OriginSource
from traderia.mt5 import translate
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.feed import ConnectorFeed
from traderia.mt5.timestamps import ClockError, ProbeStatus, TimestampConvention, TimestampNormalizer

pytestmark = pytest.mark.unit

REFUSED: Final = "réservée à la simulation"
BROKER_NOW: Final = START + timedelta(seconds=OFFSET_SECONDS)
"""L'heure brute du courtier factice, lue ici comme celle d'un serveur en UTC."""


@dataclass(frozen=True)
class Declared:
    data_origin: Any


class Unverified:
    """Une source dont le compte n'est pas encore vérifié : elle ne dit pas sa provenance."""

    @property
    def data_origin(self) -> DataOrigin:
        raise BrokerConnectionError("compte pas encore vérifié")


SIMULATION: Final = Declared(DataOrigin.SIMULATED)
OTHERS: Final = [
    *(pytest.param(o, id=f"origin-{n}") for n, o in enumerate(DataOrigin) if o is not DataOrigin.SIMULATED),
    pytest.param(None, id="absent"),
    pytest.param("AUTRE", id="unknown"),
]


def utc_clock() -> TimestampNormalizer:
    return TimestampNormalizer(ACCOUNT_REF, TimestampConvention.UTC)


def zero_clock() -> TimestampNormalizer:
    """À l'heure du serveur, avec un écart nul confirmé par deux mesures."""
    normalizer = server_clock()
    for created in (BROKER_NOW - 2 * MINUTE, BROKER_NOW):
        normalizer.assess(measured(created, 0))
    return normalizer


def held() -> FakeBroker:
    """Un courtier factice avec un prix et une position."""
    broker, _ = priced()
    broker.inject_position(FX, Side.BUY, Decimal("0.01"), stop_loss=Decimal("1.07000"))
    return broker


def origin_of(source: Declared, normalizer: TimestampNormalizer) -> dict[str, Any]:
    return {"source": source, "mode": TradingMode.DEMO, "account_ref": ACCOUNT_REF, "normalizer": normalizer}


def a_position(broker: FakeBroker, source: Declared, normalizer: TimestampNormalizer) -> object:
    return translate.position_state(broker.positions()[0], normalizer, source=source)


def an_account(broker: FakeBroker, source: Declared, normalizer: TimestampNormalizer) -> object:
    return translate.account_snapshot(
        broker.account_info(),
        broker.terminal_info(),
        (),
        snapshot_id=uuid7(),
        captured_at=START,
        server_time_raw_msc=broker.last_tick(FX).time_msc,
        **origin_of(source, normalizer),
    )


def a_tick(broker: FakeBroker, source: Declared, normalizer: TimestampNormalizer) -> object:
    return translate.tick(broker.last_tick(FX), symbol=FX, **origin_of(source, normalizer))


def some_ticks(broker: FakeBroker, source: Declared, normalizer: TimestampNormalizer) -> object:
    columns = broker.ticks_range(FX, START_SERVER_S * 1000, (START_SERVER_S + 60) * 1000)
    assert len(columns) == 1
    return translate.ticks(columns, symbol=FX, **origin_of(source, normalizer))


def some_bars(broker: FakeBroker, source: Declared, normalizer: TimestampNormalizer) -> object:
    columns = broker.bars_range(FX, "M1", START_SERVER_S, START_SERVER_S + 60)
    assert len(columns) == 1
    return translate.bars(columns, symbol=FX, timeframe="M1", **origin_of(source, normalizer))


def a_deal(broker: FakeBroker, source: Declared, normalizer: TimestampNormalizer) -> object:
    info = broker.account_info()
    return translate.deal_record(
        deal(),
        login=info.login,
        server=info.server,
        currency=info.currency,
        record_id=uuid7(),
        recorded_at=START,
        resolve_command=NOTHING.get,
        **origin_of(source, normalizer),
    )


type Conversion = Callable[[FakeBroker, Declared, TimestampNormalizer], object]
CONVERSIONS: Final = [
    pytest.param(a_position, id="position"),
    pytest.param(an_account, id="account"),
    pytest.param(a_tick, id="tick"),
    pytest.param(some_ticks, id="ticks"),
    pytest.param(some_bars, id="bars"),
    pytest.param(a_deal, id="deal"),
]


def feed_from(source: OriginSource, normalizer: TimestampNormalizer) -> tuple[ConnectorFeed, DirectService]:
    service = DirectService(held())
    return ConnectorFeed(cast(Any, service), source, normalizer, TradingMode.DEMO, ACCOUNT_REF), service


# --- refus ------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("convert", CONVERSIONS)
@pytest.mark.parametrize("origin", OTHERS)
def test_nothing_from_another_source_is_converted_as_utc(origin: Any, convert: Conversion) -> None:
    with pytest.raises(ClockError, match=REFUSED):
        convert(held(), Declared(origin), utc_clock())


@pytest.mark.parametrize("convert", CONVERSIONS)
@pytest.mark.parametrize("origin", OTHERS)
def test_a_measure_of_zero_does_not_open_the_utc_convention(origin: Any, convert: Conversion) -> None:
    normalizer = utc_clock()
    assert normalizer.assess(measured(START, 0)).status is ProbeStatus.CONSISTENT
    with pytest.raises(ClockError, match=REFUSED):
        convert(held(), Declared(origin), normalizer)


@pytest.mark.parametrize("read", READS)
@pytest.mark.parametrize("origin", OTHERS)
def test_no_history_of_another_source_is_requested_as_utc(origin: Any, read: Read) -> None:
    feed, service = feed_from(Declared(origin), utc_clock())
    with pytest.raises(BrokerClockError):
        read(feed, START, START + MINUTE)
    assert service.reads == []


@pytest.mark.parametrize("origin", OTHERS)
def test_no_window_of_another_source_is_readable_as_utc(origin: Any) -> None:
    feed, _ = feed_from(Declared(origin), utc_clock())
    with pytest.raises(BrokerClockError):
        feed.readable(START, START + MINUTE)


def test_an_unverified_source_keeps_its_own_error_under_utc() -> None:
    """La relève la dit déjà « source indisponible » : ce n'est pas une heure refusée."""
    feed, service = feed_from(Unverified(), utc_clock())
    with pytest.raises(BrokerConnectionError):
        feed.readable(START, START + MINUTE)
    with pytest.raises(BrokerConnectionError):
        feed.ticks(FX, START, START + MINUTE)
    assert service.reads == []


# --- ce qui est admis ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize("convert", CONVERSIONS)
def test_the_simulation_is_still_converted_as_utc_without_a_measure(convert: Conversion) -> None:
    assert convert(held(), SIMULATION, utc_clock())


@pytest.mark.parametrize("read", READS)
def test_the_history_of_the_simulation_is_still_read_as_utc(read: Read) -> None:
    feed, service = feed_from(SIMULATION, utc_clock())
    assert feed.readable(BROKER_NOW, BROKER_NOW + MINUTE) == ((BROKER_NOW, BROKER_NOW + MINUTE),)
    assert len(read(feed, BROKER_NOW, BROKER_NOW + MINUTE).rows) == 1
    assert len(service.reads) == 1


def test_a_server_really_in_utc_gets_a_zero_offset_from_two_measures() -> None:
    normalizer, value = server_clock(), int(START.timestamp())
    normalizer.assess(measured(START - 2 * MINUTE, 0))
    with pytest.raises(ClockError):
        normalizer.to_utc(value)
    normalizer.assess(measured(START, 0))
    assert [change.offset_seconds for change in normalizer.history] == [0]
    assert (normalizer.to_utc(value), normalizer.to_raw(START)) == (START, value)


@pytest.mark.parametrize("origin", [pytest.param(o, id=f"xm-{n}") for n, o in enumerate(sorted(XM_ORIGINS))])
def test_a_position_of_a_server_in_utc_is_dated_once_its_offset_is_measured(origin: DataOrigin) -> None:
    position = translate.position_state(held().positions()[0], zero_clock(), source=Declared(origin))
    assert position.opened_at == BROKER_NOW


def test_a_measured_account_is_dated_without_asking_its_origin() -> None:
    feed, _ = feed_from(Unverified(), zero_clock())
    assert feed.readable(BROKER_NOW - MINUTE, BROKER_NOW) == ((BROKER_NOW - MINUTE, BROKER_NOW),)
    assert translate.position_state(held().positions()[0], zero_clock(), source=Unverified()).opened_at == BROKER_NOW
