"""Quand photographier le compte, quoi refuser, quand dire le retard (``control_service.xm_snapshot_pace``, ADR 0058).

Ici, les règles seules, sans courtier ni base. Leur branchement se prouve dans ``test_xm_snapshots.py``. Les durées sont
écrites dans l'essai, jamais lues dans le module : un nombre changé là-bas doit rougir ici."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest
from structlog.testing import capture_logs

from traderia.control_service.xm_snapshot_pace import SnapshotPace, Turn
from traderia.core.contracts import Side
from traderia.core.ports import BrokerPosition

pytestmark = pytest.mark.unit

ACCOUNT = "sim-s01"
PERIOD = 60
RETRY = 10
LATE = 120
AGAIN = 300
HOUR = 1_798_000_000_000

ONE = BrokerPosition(
    ticket=1,
    identifier=1,
    symbol="EURUSD",
    side=Side.BUY,
    volume=Decimal("0.02"),
    open_price=Decimal("1.10000"),
    current_price=Decimal("1.10000"),
    stop_loss=Decimal("1.05000"),
    take_profit=None,
    open_time_msc=HOUR,
    magic=0,
    comment="",
    profit=Decimal(0),
    swap=Decimal(0),
    reason_raw=0,
)


class Bench:
    def __init__(self) -> None:
        self.now = 1000.0
        self.seen: tuple[BrokerPosition, ...] | None = ()
        self.closed = False
        self.pace = SnapshotPace(
            account_ref=ACCOUNT,
            seen=lambda: self.seen,
            markets_closed=lambda: self.closed,
            monotonic=lambda: self.now,
        )

    def writes(self, *positions: BrokerPosition) -> None:
        """Un essai entier, réussi."""
        assert self.pace.begins() is Turn.TRYING
        assert self.pace.server_hour(HOUR, positions) == HOUR
        self.pace.written(positions)

    def fails(self) -> None:
        """Un essai qu'une erreur du courtier ou de la base interrompt : plus aucun appel après ``begins``."""
        assert self.pace.begins() is Turn.TRYING

    def refused(self, hour: int | None = None) -> None:
        """Un essai refusé, par défaut faute de prix."""
        if self.pace.begins() is Turn.TRYING:
            assert self.pace.server_hour(hour, (replace(ONE, open_time_msc=0),)) is None


@pytest.fixture
def bench() -> Bench:
    return Bench()


def said(act: Callable[[], object]) -> list[dict[str, Any]]:
    with capture_logs() as logs:
        act()
    return [dict(log) for log in logs]


def late(seconds: int, reason: str | None) -> dict[str, Any]:
    return {
        "event": "xm_snapshots.late",
        "log_level": "critical",
        "account_ref": ACCOUNT,
        "late_seconds": seconds,
        "reason": reason,
    }


def refusal(reason: str, error_type: str | None = None) -> dict[str, Any]:
    return {
        "event": "xm_snapshots.refused",
        "log_level": "warning",
        "account_ref": ACCOUNT,
        "reason": reason,
        "error_type": error_type,
    }


WRITTEN_AGAIN = {"event": "xm_snapshots.written_again", "log_level": "info", "account_ref": ACCOUNT}


# --- la cadence -------------------------------------------------------------------------------------------------------


def test_one_is_due_at_the_start_then_every_minute(bench: Bench) -> None:
    bench.writes()
    bench.now += PERIOD - 1
    assert bench.pace.begins() is Turn.NOT_DUE
    bench.now += 1
    assert bench.pace.begins() is Turn.TRYING


def test_the_minute_counts_from_the_start_of_the_try(bench: Bench) -> None:
    """La lecture et l'écriture ont pris cinq secondes : la photographie date de leur début."""
    assert bench.pace.begins() is Turn.TRYING
    bench.now += 5
    bench.pace.written(())
    bench.now += PERIOD - 5
    assert bench.pace.begins() is Turn.TRYING


@pytest.mark.parametrize(
    "after",
    [
        (),
        (ONE, replace(ONE, ticket=2)),
        (replace(ONE, ticket=2),),
        (replace(ONE, volume=Decimal("0.01")),),
        (replace(ONE, stop_loss=None),),
        (replace(ONE, take_profit=Decimal("1.20000")),),
    ],
)
def test_a_change_of_the_positions_does_not_wait(bench: Bench, after: tuple[BrokerPosition, ...]) -> None:
    bench.writes(ONE)
    bench.seen = after
    assert bench.pace.begins() is Turn.TRYING


def test_a_result_that_moves_or_positions_not_read_wait_for_the_minute(bench: Bench) -> None:
    bench.writes(ONE)
    bench.seen = (replace(ONE, profit=Decimal(5), current_price=Decimal("1.20000")),)
    assert bench.pace.begins() is Turn.NOT_DUE
    bench.seen = None
    assert bench.pace.begins() is Turn.NOT_DUE


def test_a_try_is_noted_before_its_reading(bench: Bench) -> None:
    """Une erreur a remonté : rien n'a été dit après ``begins``, et le repos tient quand même."""
    bench.fails()
    bench.now += RETRY - 1
    assert bench.pace.begins() is Turn.RESTING
    assert bench.pace.doubts() == ("SNAPSHOT_LATE",)
    bench.now += 1
    assert bench.pace.begins() is Turn.TRYING


def test_after_a_success_a_change_does_not_wait_for_the_rest(bench: Bench) -> None:
    bench.writes()
    bench.now += 1
    bench.seen = (ONE,)
    assert bench.pace.begins() is Turn.TRYING


# --- les refus --------------------------------------------------------------------------------------------------------


def test_each_refusal_is_told_once_then_its_end(bench: Bench) -> None:
    bench.fails()
    assert said(lambda: bench.pace.server_hour(None, ())) == [refusal("NO_SERVER_HOUR")]
    assert said(lambda: bench.pace.server_hour(None, ())) == []
    assert said(lambda: bench.pace.unusable("ClockError")) == [refusal("UNUSABLE", "ClockError")]
    assert said(lambda: bench.pace.unusable("OverflowError")) == [refusal("UNUSABLE", "OverflowError")]
    bench.now += RETRY
    assert said(bench.writes) == [WRITTEN_AGAIN]
    bench.now += PERIOD
    assert said(bench.writes) == []


@pytest.mark.parametrize("hour", [0, -1])
def test_one_position_without_an_hour_refuses_them_all(bench: Bench, hour: int) -> None:
    bench.fails()
    positions = (ONE, replace(ONE, ticket=2, open_time_msc=hour))
    with capture_logs() as logs:
        assert bench.pace.server_hour(HOUR, positions) is None
    assert [dict(log) for log in logs] == [refusal("POSITION_HOUR_MISSING")]


# --- le retard --------------------------------------------------------------------------------------------------------


def told(bench: Bench, seconds: int, act: Callable[[], object]) -> list[tuple[int, dict[str, Any]]]:
    """Un passage par seconde ; chaque ligne critique avec sa seconde, comptée depuis le démarrage."""
    lines: list[tuple[int, dict[str, Any]]] = []
    for _ in range(seconds):
        bench.now += 1
        lines += [(int(bench.now) - 1000, one) for one in said(act) if one["log_level"] == "critical"]
    return lines


def test_a_refusal_that_lasts_two_minutes_is_told_then_every_five(bench: Bench) -> None:
    second = LATE + AGAIN
    assert told(bench, second, bench.refused) == [
        (LATE, late(LATE, "NO_SERVER_HOUR")),
        (second, late(second, "NO_SERVER_HOUR")),
    ]
    bench.now += RETRY
    assert said(bench.writes) == [WRITTEN_AGAIN]
    assert bench.pace.doubts() == ()


def test_an_error_after_a_refusal_erases_its_reason(bench: Bench) -> None:
    """Le retard ne cite que le dernier essai. Ici, l'erreur l'a interrompu : aucune raison à donner."""
    bench.refused()
    bench.now += RETRY
    bench.fails()
    assert told(bench, LATE - RETRY, bench.pace.begins) == [(LATE, late(LATE, None))]


def test_a_start_on_a_closed_market_waits_without_an_alert(bench: Bench) -> None:
    bench.closed = True
    assert told(bench, 4 * LATE, bench.refused) == []
    assert bench.pace.doubts() == ("SNAPSHOT_LATE",)  # les entrées restent fermées
    bench.closed = False
    assert told(bench, 1, bench.refused) == [(4 * LATE + 1, late(4 * LATE + 1, "NO_SERVER_HOUR"))]


def test_a_closed_market_hides_no_other_cause(bench: Bench) -> None:
    bench.closed = True
    assert told(bench, LATE, lambda: bench.refused(HOUR)) == [(LATE, late(LATE, "POSITION_HOUR_MISSING"))]


def test_the_entries_follow_the_photograph(bench: Bench) -> None:
    assert bench.pace.doubts() == ("SNAPSHOT_LATE",)
    bench.writes()
    assert bench.pace.doubts() == ()
    bench.now += PERIOD
    assert bench.pace.doubts() == ()  # rien n'est encore dû
    bench.fails()
    assert bench.pace.doubts() == ("SNAPSHOT_LATE",)
