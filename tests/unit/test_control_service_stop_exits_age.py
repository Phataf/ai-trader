"""Une position sans stop, un service qui redémarre sans cesse : l'alerte dit toujours depuis quand."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW
from tests.fake_broker_support import FX, GOLD
from tests.unit.test_control_service_stop_exits import MAGIC, PASS, A, Bench, bench
from traderia.control.unprotected import EntryRecord
from traderia.control_service.stop_exits import StopExits
from traderia.core.contracts.enums import CommandStatus, Side

__all__ = ["bench"]

pytestmark = pytest.mark.unit

VOLUME = Decimal("0.05")
MISSING = "stop_exits.missing"


def unsettled(signed_at: datetime | None, *, symbol: str = FX, volume: Decimal = VOLUME) -> EntryRecord:
    return EntryRecord(
        symbol=symbol,
        side=Side.BUY,
        status=CommandStatus.UNKNOWN,
        volume=volume,
        numbers_before=frozenset(),
        signed_at=signed_at,
    )


@pytest.mark.parametrize("volume", [VOLUME, Decimal("0.01")], ids=["surement-la-notre", "identite-incertaine"])
def test_a_service_that_keeps_restarting_still_says_since_when(bench: Bench, volume: Decimal) -> None:
    """Cinq démarrages, un toutes les 50 secondes. Rien ne se ferme, et l'incident garde son âge."""
    bench.open()
    bench.entries = [unsettled(NOW, volume=volume)]
    told = []
    for _ in range(5):
        bench.exits = StopExits(bench.recovery, account_ref=A, magic=MAGIC, monotonic=lambda: bench.now)
        with capture_logs() as logs:
            for _ in range(int(50 / PASS)):
                bench.decide()
        told += [log for log in logs if log["event"] == MISSING]
    assert bench.events() == []
    assert [(log["entries_unsettled"], log["oldest_signed_at"]) for log in told] == [(1, NOW.isoformat())] * 5


def test_several_entries_give_the_oldest_and_an_unread_hour_gives_none(bench: Bench) -> None:
    bench.open()
    older = NOW - timedelta(minutes=3)
    for entries, expected in (
        (
            [unsettled(NOW), unsettled(older), unsettled(older - timedelta(hours=1), symbol=GOLD)],
            (2, older.isoformat()),
        ),
        ([unsettled(NOW), unsettled(None)], (2, None)),
    ):
        bench.entries = entries
        bench.exits = StopExits(bench.recovery, account_ref=A, magic=MAGIC, monotonic=lambda: bench.now)
        with capture_logs() as logs:
            bench.decide()
        (told,) = [log for log in logs if log["event"] == MISSING]
        assert (told["entries_unsettled"], told["oldest_signed_at"]) == expected


def test_the_entry_named_by_its_number_is_the_only_one_counted(bench: Bench) -> None:
    ticket = bench.open()
    (position,) = bench.broker.positions()
    named = EntryRecord(
        symbol=FX,
        side=Side.BUY,
        status=CommandStatus.UNKNOWN,
        numbers=frozenset({position.identifier}),
        signed_at=NOW,
    )
    bench.entries = [named]
    with capture_logs() as logs:
        bench.decide()
    (told,) = [log for log in logs if log["event"] == MISSING]
    assert told["position_tickets"] == [ticket]
    assert (told["entries_unsettled"], told["oldest_signed_at"]) == (1, NOW.isoformat())
