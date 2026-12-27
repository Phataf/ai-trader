"""Longue coupure de la base (``control_service.base_outage``) : ce qui compte, ce qui remet à zéro, ce qui arrête."""

from __future__ import annotations

from collections.abc import Callable, Mapping, MutableMapping
from datetime import timedelta
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW
from traderia.control.exit_book import ExitEvent, ExitOpened
from traderia.control_service.base_outage import LIMIT, WEEKEND_LIMIT, BaseOutage
from traderia.control_service.exit_alerts import DueSince, ExitAlerts, WaitCause
from traderia.core.contracts.enums import ManagementReason
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit

A = "xm-demo-a"
PASS = 10.0
MINUTE = 60.0
CLOSE: DueSince = (7, NOW)
OTHER: DueSince = (8, NOW + timedelta(seconds=1))


class Bench:
    def __init__(self, *, qualified: bool = True) -> None:
        self.now = 1000.0
        self.closed = self.weekend = False
        self.locks = 0
        self.missing: tuple[str, ...] = ()
        self.outage = BaseOutage(
            A,
            lock=self.lock,
            guardian_qualified=qualified,
            market_closed=lambda: self.closed,
            weekend_ahead=lambda: self.weekend,
            monotonic=lambda: self.now,
        )

    def lock(self) -> tuple[str, ...]:
        self.locks += 1
        return self.missing

    def lost(self, seconds: float, *, proven: bool = True) -> None:
        """Des échecs toutes les dix secondes : ``seconds`` séparent le premier du dernier."""
        self.outage.lost(account_proven=proven)
        for _ in range(int(seconds / PASS)):
            self.now += PASS
            self.outage.lost(account_proven=proven)

    def slow(self, seconds: float, causes: Mapping[DueSince, WaitCause] | None = None) -> None:
        """La base répond, mais trop lentement pour écrire cette fermeture."""
        waiting = {CLOSE: WaitCause.BASE_SLOW} if causes is None else causes
        self.outage.exits_waiting(waiting)
        for _ in range(int(seconds / PASS)):
            self.now += PASS
            self.outage.exits_waiting(waiting)

    def whole(self, *, succeeded: bool = True, empty: bool = False) -> None:
        self.outage.answered()
        self.outage.whole_pass(succeeded=succeeded, empty=empty)


@pytest.fixture
def bench() -> Bench:
    return Bench()


def said(logs: list[MutableMapping[str, Any]], name: str) -> list[MutableMapping[str, Any]]:
    return [entry for entry in logs if entry["event"] == name and entry["log_level"] == "critical"]


# --- la durée ---------------------------------------------------------------------------------------------------------


def test_the_stop_falls_after_fifteen_minutes_and_once(bench: Bench) -> None:
    bench.lost(LIMIT.total_seconds() - PASS)
    assert bench.locks == 0
    bench.lost(PASS)
    assert bench.locks == 1
    bench.lost(10 * MINUTE)
    assert bench.locks == 1


def test_a_standby_of_the_computer_is_not_an_outage(bench: Bench) -> None:
    bench.lost(MINUTE)
    bench.now += 8 * 3600
    bench.lost(MINUTE)
    assert bench.locks == 0


def test_a_pass_that_lasts_two_minutes_counts_whole(bench: Bench) -> None:
    """Un passage n'est dit figé qu'après deux minutes : plus lent, les 15 minutes ne doivent pas en durer 30."""
    bench.outage.lost(account_proven=True)
    started = bench.now
    while not bench.locks:
        bench.now += 110
        bench.outage.lost(account_proven=True)
    assert timedelta(seconds=bench.now - started) < LIMIT + timedelta(minutes=2)


def test_two_short_cuts_add_up_until_a_whole_pass(bench: Bench) -> None:
    """Une base qui revient au début d'un passage et manque ensuite n'est pas revenue."""
    for _ in range(3):
        bench.lost(5 * MINUTE)
        bench.outage.answered()  # revenue, sans un passage entier
        bench.now += PASS
    assert bench.locks == 1


def test_a_whole_pass_starts_again_from_zero(bench: Bench) -> None:
    for _ in range(4):
        bench.lost(14 * MINUTE)
        bench.whole(succeeded=False)  # la base a répondu jusqu'au bout ; une autre étape a échoué
        bench.now += PASS
    assert bench.locks == 0


def test_the_time_the_base_answered_does_not_count(bench: Bench) -> None:
    for _ in range(200):  # trente secondes de réponses entre deux échecs isolés
        bench.lost(0)
        bench.outage.answered()
        bench.now += 30
    assert bench.locks == 0


def test_a_market_surely_closed_freezes_the_duration(bench: Bench) -> None:
    bench.lost(14 * MINUTE)
    bench.closed = True
    bench.lost(48 * 3600)
    assert bench.locks == 0
    bench.closed = False
    bench.lost(MINUTE)
    assert bench.locks == 1  # la valeur était gardée


def test_before_the_weekend_five_minutes_are_enough(bench: Bench) -> None:
    bench.lost(WEEKEND_LIMIT.total_seconds())
    assert bench.locks == 0
    bench.weekend = True
    bench.lost(PASS)
    assert bench.locks == 1


@pytest.mark.parametrize("slow", [False, True], ids=["coupure", "base-lente"])
def test_a_shorter_limit_stops_nothing_while_the_market_is_closed(bench: Bench, slow: bool) -> None:
    """Dix minutes comptées, puis le marché ferme pour le week-end : la limite tombe à cinq, et rien ne se fermerait."""
    fail: Callable[[float], None] = bench.slow if slow else bench.lost
    fail(10 * MINUTE)
    bench.closed = bench.weekend = True
    fail(5 * MINUTE)
    assert bench.locks == 0
    bench.closed = False
    fail(PASS)
    assert bench.locks == 1


# --- l'alerte sans l'arrêt --------------------------------------------------------------------------------------------


def test_the_alert_is_immediate_and_repeated_even_before_the_account_is_proven(bench: Bench) -> None:
    with capture_logs() as logs:
        bench.lost(20 * MINUTE, proven=False)
    assert bench.locks == 0
    lasting = said(logs, "base_outage.lasting")
    assert len(lasting) == 5 and {entry["counted_seconds"] for entry in lasting} == {0}


def test_a_guardian_not_qualified_gives_the_alert_alone() -> None:
    bench = Bench(qualified=False)
    with capture_logs() as logs:
        bench.lost(25 * MINUTE)
    assert bench.locks == 0
    reached = said(logs, "base_outage.limit_reached")
    assert len(reached) == 3 and all(entry["closing"] is False for entry in reached)


def test_an_account_proven_empty_is_not_locked(bench: Bench) -> None:
    bench.whole(empty=True)
    with capture_logs() as logs:
        bench.lost(30 * MINUTE)
    assert bench.locks == 0 and said(logs, "base_outage.lasting")


@pytest.mark.parametrize("when", ["avant-la-coupure", "pendant-le-dernier-passage"])
def test_a_send_begun_since_ends_that_exception(bench: Bench, when: str) -> None:
    if when == "avant-la-coupure":
        bench.whole(empty=True)
        bench.outage.sending()
    else:
        bench.outage.sending()  # après la lecture qui a trouvé le compte vide
        bench.whole(empty=True)
    bench.lost(LIMIT.total_seconds())
    assert bench.locks == 1


def test_the_next_whole_pass_proves_the_account_empty_again(bench: Bench) -> None:
    bench.outage.sending()
    bench.whole(empty=True)
    bench.whole(empty=True)
    bench.lost(30 * MINUTE)
    assert bench.locks == 0


@pytest.mark.parametrize("empty", [True, False], ids=["lu-vide", "position-lue"])
def test_a_failed_pass_never_changes_what_was_believed(bench: Bench, empty: bool) -> None:
    bench.whole(empty=not empty)
    bench.whole(succeeded=False, empty=empty)
    bench.lost(LIMIT.total_seconds())
    assert bench.locks == (1 if empty else 0)


def test_a_stop_not_in_place_is_asked_again(bench: Bench) -> None:
    bench.missing = ("verrou non posé",)
    with capture_logs() as logs:
        bench.lost(LIMIT.total_seconds() + 2 * PASS)
    assert bench.locks == 3 and len(said(logs, "base_outage.stop_not_in_place")) == 3
    bench.missing = ()
    bench.lost(5 * PASS)
    assert bench.locks == 4


# --- une base trop lente ----------------------------------------------------------------------------------------------


def test_a_close_the_base_is_too_slow_to_write_counts_like_an_outage(bench: Bench) -> None:
    """Des lectures rapides et des passages entiers ne la remettent pas à zéro."""
    for _ in range(int(LIMIT.total_seconds() / PASS)):
        bench.slow(0)
        bench.whole(succeeded=False)
        bench.now += PASS
    assert bench.locks == 0
    bench.slow(0)
    assert bench.locks == 1


@pytest.mark.parametrize(
    "causes", [{CLOSE: WaitCause.PREVIOUS_UNSETTLED}, {OTHER: WaitCause.OTHER}], ids=["partie", "position-fermee"]
)
def test_a_close_written_at_last_forgets_its_duration(bench: Bench, causes: Mapping[DueSince, WaitCause]) -> None:
    bench.slow(14 * MINUTE)
    bench.outage.exits_waiting(causes)
    bench.slow(14 * MINUTE)
    assert bench.locks == 0


def test_two_closes_never_add_their_durations(bench: Bench) -> None:
    bench.slow(10 * MINUTE, {CLOSE: WaitCause.BASE_SLOW, OTHER: WaitCause.POSITION_DOUBT})
    bench.slow(10 * MINUTE, {CLOSE: WaitCause.POSITION_DOUBT, OTHER: WaitCause.BASE_DOWN})
    assert bench.locks == 0


@pytest.mark.parametrize("cause", [WaitCause.POSITION_DOUBT, WaitCause.MARKET_CLOSED, WaitCause.BROKER_DOWN])
def test_a_close_held_by_something_else_does_not_advance(bench: Bench, cause: WaitCause) -> None:
    bench.slow(14 * MINUTE)
    bench.slow(20 * MINUTE, {CLOSE: cause})
    assert bench.locks == 0
    bench.slow(MINUTE)
    assert bench.locks == 1  # la valeur était gardée


def test_a_cut_goes_on_with_the_duration_of_a_slow_base(bench: Bench) -> None:
    bench.slow(10 * MINUTE)
    bench.lost(5 * MINUTE)
    assert bench.locks == 1


def test_the_causes_come_from_the_alerts_of_the_waiting_closes() -> None:
    pending: list[ExitEvent] = [
        ExitOpened(account_ref=A, position_ticket=OTHER[0], reason=ManagementReason.HOLDING_RULE, at=OTHER[1])
    ]
    alerts = ExitAlerts(A, unconfirmed=lambda: pending, clock=FixedClock(NOW), monotonic=lambda: 0.0)
    alerts.held_back(CLOSE, WaitCause.BASE_SLOW)
    alerts.look([CLOSE])
    assert alerts.why_waiting == {CLOSE: WaitCause.BASE_SLOW, OTHER: WaitCause.BASE_DOWN}  # l'autre n'est pas au carnet
    pending.clear()
    alerts.left(CLOSE)
    alerts.look([CLOSE, OTHER])
    assert alerts.why_waiting == {CLOSE: WaitCause.PREVIOUS_UNSETTLED, OTHER: WaitCause.OTHER}


def test_an_empty_account_does_not_excuse_a_close_that_is_due(bench: Bench) -> None:
    bench.whole(empty=True)
    bench.slow(LIMIT.total_seconds())
    assert bench.locks == 1
