"""Un compte sans mesure de l'heure du serveur est refusé, nommément B, C et R, même quand A a été mesuré.

Seules les références des comptes servent ici : le courtier est factice, aucun terminal n'est ouvert. R est le compte de
recette, un compte de démonstration ; aucun compte réel n'est nommé ni visé. Une référence inventée, inconnue du dépôt,
est refusée de même : aucune liste de noms n'intervient. Chaque refus est suivi de son témoin : les mêmes lecteurs
rendent un prix, un compte et des ticks après deux mesures de CE compte. Le refus vient donc bien de l'absence de
mesure, et de rien d'autre.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any, Final, cast

import pytest

from tests.fake_broker_support import FX, GOLD, OFFSET_SECONDS, START
from tests.unit.test_mt5_clock_periods import measured, raw
from tests.unit.test_mt5_clock_readers import MINUTE, NOTHING, READS, DirectService, Read, priced
from traderia.core.contracts import TradingMode
from traderia.core.ports import BrokerClockError
from traderia.mt5.feed import ConnectorFeed
from traderia.mt5.timestamps import ClockError, TimestampConvention, TimestampNormalizer
from traderia.runtime.broker import BrokerFactsReader

pytestmark = pytest.mark.unit

MEASURED: Final = "xm-demo-a"
UNMEASURED: Final = [
    pytest.param("xm-demo-b", id="b"),
    pytest.param("xm-demo-c", id="c"),
    pytest.param("xm-demo-r", id="r"),
    pytest.param("xm-demo-inconnu", id="unknown"),
]


def clock_of(account_ref: str) -> TimestampNormalizer:
    return TimestampNormalizer(account_ref, TimestampConvention.SERVER_LOCAL)


def measure(normalizer: TimestampNormalizer) -> None:
    """Deux mesures concordantes, à deux minutes l'une de l'autre."""
    for created in (START - 2 * MINUTE, START):
        normalizer.assess(measured(created, OFFSET_SECONDS))


@pytest.mark.parametrize("account_ref", UNMEASURED)
def test_no_time_of_an_unmeasured_account_is_converted(account_ref: str) -> None:
    first, other = clock_of(MEASURED), clock_of(account_ref)
    measure(first)
    value = raw(START, OFFSET_SECONDS)
    assert first.to_utc(value) == START  # A est mesuré : son écart ne sert qu'à lui
    conversions: list[tuple[Callable[[], object], object]] = [
        (lambda: other.to_utc(value), START),
        (lambda: other.to_utc_msc(value * 1000), START),
        (lambda: other.stamp(value * 1000).utc, START),
        (lambda: other.to_raw(START), value),
        (lambda: other.raw_window(START - MINUTE, START), (raw(START - MINUTE, OFFSET_SECONDS), value)),
    ]
    for convert, _ in conversions:
        with pytest.raises(ClockError, match="aucun écart du serveur confirmé"):
            convert()
    assert other.readable(START - MINUTE, START) == ()
    measure(other)
    for convert, expected in conversions:
        assert convert() == expected
    assert other.readable(START - MINUTE, START) == ((START - MINUTE, START),)


@pytest.mark.parametrize("account_ref", UNMEASURED)
def test_an_unmeasured_account_gives_neither_a_price_nor_an_account(account_ref: str) -> None:
    broker, clock = priced()
    normalizer = clock_of(account_ref)
    reader = BrokerFactsReader(
        account_ref=account_ref,
        broker=broker,
        clock=clock,
        mode=TradingMode.DEMO,
        normalizer=normalizer,
        resolve_command=NOTHING.get,
        guardian_magic=None,
        server_clock=None,
        other_accounts=None,
    )

    def seen() -> tuple[datetime | None, datetime | None]:
        facts = reader.broker_facts(account_ref, GOLD, frozenset())
        assert facts.symbols is not None
        tick = facts.symbols[GOLD].tick
        return (
            None if tick is None else tick.time_utc,
            None if facts.account is None else facts.account.server_time,
        )

    assert seen() == (None, None)
    measure(normalizer)
    assert seen() == (START, START)


@pytest.mark.parametrize("read", READS)
@pytest.mark.parametrize("account_ref", UNMEASURED)
def test_no_history_of_an_unmeasured_account_is_requested(account_ref: str, read: Read) -> None:
    broker, _ = priced()
    normalizer, service = clock_of(account_ref), DirectService(broker)
    feed = ConnectorFeed(cast(Any, service), broker, normalizer, TradingMode.DEMO, account_ref)
    with pytest.raises(BrokerClockError):
        read(feed, START, START + MINUTE)
    assert service.reads == []
    measure(normalizer)
    assert [row.symbol for row in read(feed, START, START + MINUTE).rows] == [FX]
    assert len(service.reads) == 1
