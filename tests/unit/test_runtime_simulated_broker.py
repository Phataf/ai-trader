"""Cotations poussées au courtier factice : toutes, dans l'ordre, une fois ; fermé et en panne ne se confondent pas."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from tests.factories import NOW
from tests.fake_broker_support import FX, GOLD, fx_symbol, gold_symbol, make_broker
from tests.simulation_support import SESSION, session_account
from traderia.control_service.loop import Quotes
from traderia.core.contracts import DataOrigin
from traderia.core.ports import FixedClock
from traderia.mt5.fake_broker import FakeBroker
from traderia.runtime.simulated_broker import QuotePump, open_fake_broker, utc_server_clock
from traderia.storage.simulated_quotes import Quote, QuoteSourceError

pytestmark = pytest.mark.unit

SPREAD = Decimal("0.00010")
WINDOW = timedelta(seconds=10)


class Tape:
    """Cotations écrites d'avance ; note chaque fenêtre demandée."""

    def __init__(self, **quotes: list[tuple[int, str]]) -> None:
        self.quoted = quotes
        self.asked: list[tuple[str, datetime, datetime]] = []
        self.failure: Exception | None = None
        self.is_closed = False

    def quotes(self, symbol: str, after: datetime, until: datetime) -> tuple[Quote, ...]:
        self.asked.append((symbol, after, until))
        if self.failure is not None:
            raise self.failure
        found = [(NOW + timedelta(seconds=at), Decimal(bid)) for at, bid in self.quoted.get(symbol, [])]
        return tuple((at, bid, bid + SPREAD) for at, bid in found if after < at <= until)

    def closed(self, moment: datetime) -> bool:
        del moment
        return self.is_closed


def pumped(tape: Tape, *symbols: str) -> tuple[QuotePump, FakeBroker, FixedClock]:
    clock = FixedClock(NOW)
    broker = make_broker(clock, symbols=(fx_symbol(), gold_symbol()))
    return QuotePump(broker, tape, symbols, clock, WINDOW), broker, clock


def recorded(broker: FakeBroker, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Decimal, int]]:
    seen: list[tuple[str, Decimal, int]] = []
    push: Callable[..., object] = broker.push_tick

    def noted(symbol: str, bid: Decimal, ask: Decimal, *, time_msc: int) -> object:
        seen.append((symbol, bid, time_msc))
        return push(symbol, bid, ask, time_msc=time_msc)

    monkeypatch.setattr(broker, "push_tick", noted)
    return seen


def test_every_quote_since_the_last_pass_is_pushed_once_and_in_order(monkeypatch: pytest.MonkeyPatch) -> None:
    tape = Tape(**{FX: [(-20, "1.0"), (-4, "1.1"), (2, "1.2"), (4, "1.3")], GOLD: [(-2, "2000"), (3, "2001")]})
    pump, broker, clock = pumped(tape, FX, GOLD)
    seen = recorded(broker, monkeypatch)
    first = pump.push()
    clock.advance(6)
    second = pump.push()
    start = int(NOW.timestamp())
    assert [(symbol, bid, at // 1000 - start) for symbol, bid, at in seen] == [
        (FX, Decimal("1.1"), -4),
        (GOLD, Decimal(2000), -2),
        (FX, Decimal("1.2"), 2),
        (GOLD, Decimal(2001), 3),
        (FX, Decimal("1.3"), 4),
    ]
    assert tape.asked[0] == (FX, NOW - WINDOW, NOW)
    assert tape.asked[2] == (FX, NOW, NOW + timedelta(seconds=6))
    assert (first.state, first.last_quote_at) == (Quotes.CURRENT, NOW - timedelta(seconds=2))
    assert (second.state, second.last_quote_at) == (Quotes.CURRENT, NOW + timedelta(seconds=4))


def test_a_closed_market_is_said_by_the_source(monkeypatch: pytest.MonkeyPatch) -> None:
    tape = Tape()
    tape.is_closed = True
    pump, broker, _ = pumped(tape, FX)
    seen = recorded(broker, monkeypatch)
    assert (pump.push().state, seen) == (Quotes.CLOSED, [])


@pytest.mark.parametrize("failure", [QuoteSourceError("trou"), OSError("disque"), RuntimeError("jeu")])
def test_a_failure_is_no_closure_and_loses_no_quote(monkeypatch: pytest.MonkeyPatch, failure: Exception) -> None:
    tape = Tape(**{FX: [(-2, "1.1"), (3, "1.2")]})
    pump, broker, clock = pumped(tape, FX)
    seen = recorded(broker, monkeypatch)
    pump.push()
    clock.advance(4)
    tape.failure = failure
    failed = pump.push()
    assert (failed.state, failed.last_quote_at) == (Quotes.FAILED, NOW - timedelta(seconds=2))
    tape.failure = None
    clock.advance(2)
    assert pump.push().last_quote_at == NOW + timedelta(seconds=3)
    assert [bid for _, bid, _ in seen] == [Decimal("1.1"), Decimal("1.2")]


def test_the_broker_opens_with_the_capital_of_the_mandate_and_the_identity_of_the_session() -> None:
    broker = open_fake_broker((fx_symbol(),), account=session_account(), balance=Decimal(100), clock=FixedClock(NOW))
    info = broker.account_info()
    assert (info.login, info.server, info.balance, info.currency) == (1, "traderia-simulation", Decimal(100), "USD")
    assert broker.data_origin is DataOrigin.SIMULATED


def test_the_fictitious_server_is_on_utc() -> None:
    sample = utc_server_clock(SESSION, FixedClock(NOW))
    assert (sample.account_ref, sample.offset_seconds) == (SESSION, 0)
    assert sample.server_time_raw == int(NOW.timestamp())
