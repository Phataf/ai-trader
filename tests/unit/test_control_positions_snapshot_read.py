"""A positions snapshot comes only from one complete, successful, unfiltered read (1.7.3, two readings).

The owner asked for « deux lectures complètes, distinctes … sans réutilisation ». A read that fails, that is cut short,
that is filtered or that carries a ticket twice never builds a ``PositionsSnapshot``: the error goes up, nothing is
observed, and the wait for a second reading is not advanced. Each snapshot gets a new reading identifier, so the same
read can never serve as both readings. In ``src``, only ``read_snapshot`` builds a snapshot.
"""

from __future__ import annotations

import re
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from tests.factories import NOW
from traderia.control.absence import AbsenceWatch, PartialPositionsReadError, read_snapshot
from traderia.core.contracts.enums import Side
from traderia.core.ports import BrokerPosition, FixedClock

pytestmark = pytest.mark.unit

A = "xm-demo-a"
SRC = Path(__file__).resolve().parents[2] / "src" / "traderia"


def position(ticket: int) -> BrokerPosition:
    return BrokerPosition(
        ticket=ticket,
        identifier=ticket,
        symbol="EURUSD",
        side=Side.BUY,
        volume=Decimal("0.01"),
        open_price=Decimal("1.1"),
        current_price=Decimal("1.1"),
        stop_loss=Decimal("1.09"),
        take_profit=None,
        open_time_msc=0,
        magic=0,
        comment="",
        profit=Decimal(0),
        swap=Decimal(0),
        reason_raw=0,
    )


class Reader:
    """Port courtier réduit à ``positions`` : rend ``answer`` ou lève ``error``, et garde les filtres reçus."""

    def __init__(self, *answer: BrokerPosition, error: Exception | None = None) -> None:
        self.answer = answer
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        self.calls.append({"symbol": symbol, "magic": magic, "comment": comment})
        if self.error is not None:
            raise self.error
        return self.answer


class Mono:
    def __init__(self, start: float = 1000.0) -> None:
        self.value = start

    def __call__(self) -> float:
        return self.value


def test_a_complete_read_gives_every_ticket_and_both_clocks() -> None:
    clock, mono = FixedClock(NOW), Mono(1234.5)
    snapshot = read_snapshot(Reader(position(1), position(2)), account_ref=A, clock=clock, monotonic=mono)
    assert snapshot.tickets == frozenset({1, 2})
    assert snapshot.at == NOW
    assert snapshot.monotonic == 1234.5


def test_the_read_is_never_filtered() -> None:
    reader = Reader(position(1))
    read_snapshot(reader, account_ref=A, clock=FixedClock(NOW), monotonic=Mono())
    assert reader.calls == [{"symbol": None, "magic": None, "comment": None}]


class ReadFailedError(Exception):
    pass


@pytest.mark.parametrize("error", [ReadFailedError("positions_get vide"), TimeoutError(), AttributeError("ligne")])
def test_a_failed_or_cut_read_builds_no_snapshot_and_the_error_goes_up(error: Exception) -> None:
    with pytest.raises(type(error)):
        read_snapshot(Reader(error=error), account_ref=A, clock=FixedClock(NOW), monotonic=Mono())


def test_a_ticket_read_twice_is_not_a_complete_read() -> None:
    with pytest.raises(PartialPositionsReadError):
        read_snapshot(Reader(position(1), position(1)), account_ref=A, clock=FixedClock(NOW), monotonic=Mono())


def test_each_read_has_its_own_identifier() -> None:
    reader, clock, mono = Reader(), FixedClock(NOW), Mono()
    first = read_snapshot(reader, account_ref=A, clock=clock, monotonic=mono)
    second = read_snapshot(reader, account_ref=A, clock=clock, monotonic=mono)
    assert first.reading_id != second.reading_id


def test_a_failed_second_read_neither_proves_nor_moves_the_first() -> None:
    """Une première lecture sans la position, puis une seconde qui échoue : aucune preuve, la première reste la
    référence, et seule une seconde lecture complète, distincte, 10 s plus tard, prouve l'absence."""
    watch, clock, mono = AbsenceWatch(), FixedClock(NOW), Mono()
    first = read_snapshot(Reader(), account_ref=A, clock=clock, monotonic=mono)
    assert watch.observe(A, 7, first) is None
    clock.advance(10)
    mono.value += 10
    with pytest.raises(ReadFailedError):
        watch.observe(A, 7, read_snapshot(Reader(error=ReadFailedError()), account_ref=A, clock=clock, monotonic=mono))
    proof = watch.observe(A, 7, read_snapshot(Reader(), account_ref=A, clock=clock, monotonic=mono))
    assert proof is not None
    assert proof.first_reading_id == first.reading_id
    assert proof.read_at == NOW + timedelta(seconds=10)


def test_only_read_snapshot_builds_a_snapshot_in_src() -> None:
    builders = [
        path.relative_to(SRC).as_posix()
        for path in SRC.rglob("*.py")
        if re.search(r"\bPositionsSnapshot\(", path.read_text(encoding="utf-8"))
    ]
    assert builders == ["control/absence.py"]
    source = (SRC / "control" / "absence.py").read_text(encoding="utf-8")
    assert len(re.findall(r"\bPositionsSnapshot\(", source)) == 1
