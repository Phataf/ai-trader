"""La lecture du compte quand la liste des ordres en attente manque ou montre un ordre inconnu.

Elle reste valable, et dit que la liste n'est pas complète. Une panne plus large que cette liste la fait échouer.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest

from tests.unit.test_mt5_reconcile import order
from tests.unit.test_runtime_exit_without_orders import Quota
from tests.unit.test_runtime_xm_exits import Bench
from tests.unit.test_runtime_xm_reading import OURS, A
from tests.unit.test_runtime_xm_reading_unproven import Reading, kind
from tests.unit.test_runtime_xm_steps import Case, Running
from traderia.control_service.xm_loop import Ended, EndKind, Halt, ServiceHaltError
from traderia.core.ports import BrokerConnectionError, BrokerError, BrokerOrder, BrokerPosition
from traderia.mt5.errors import AttestationError, NotVerifiedError, UnknownOrder, UnknownOrdersError, WrongThreadError
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.runtime.xm_exits import ExitDoubt
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_reading import UnprovenListError

pytestmark = pytest.mark.unit

ABSENT = [BrokerError("lecture"), QuotaBusyError("occupé")]
UNREADABLE = ValueError("valeur illisible")
RESTING = order(5, done=False)
UNKNOWN = {21: UnknownOrder.CHANGING}


def incomplete() -> UnknownOrdersError:
    return UnknownOrdersError(readable=(RESTING,), unknown=UNKNOWN)


@pytest.fixture
def reading() -> Reading:
    return Reading()


def test_a_whole_list_says_so_even_when_it_is_empty(reading: Reading) -> None:
    found = reading.reader.read()
    assert found.orders == () and found.orders_whole
    assert not found.orders_missing and dict(found.unknown_orders) == {}


@pytest.mark.parametrize("error", [*ABSENT, UNREADABLE], ids=kind)
def test_a_missing_list_keeps_the_positions_and_is_never_said_empty(reading: Reading, error: Exception) -> None:
    """Un ordre dont une valeur ne se lit pas ne donne pas de numéro, mais il a été vu."""
    reading.account.orders_error = error
    found = reading.reader.read()
    assert found.positions == (OURS,)
    assert found.orders_error is error and found.orders_missing and not found.orders_whole
    assert found.orders_seen is (error is UNREADABLE)


def test_an_incomplete_list_keeps_the_orders_it_could_read(reading: Reading) -> None:
    reading.account.orders_error = incomplete()
    found = reading.reader.read()
    assert found.positions == (OURS,) and found.orders == (RESTING,)
    assert dict(found.unknown_orders) == UNKNOWN
    assert not found.orders_whole and not found.orders_missing and found.orders_seen


def test_a_full_quota_skips_the_orders_without_making_the_loop_sleep(
    reading: Reading, monkeypatch: pytest.MonkeyPatch
) -> None:
    quota, account = Quota(places=1), reading.account
    positions, orders = account.positions, account.open_orders
    reading.reader._brief = quota.patience.brief

    def read_positions(**asked: Any) -> tuple[BrokerPosition, ...]:
        quota.one()
        return positions(**asked)

    def read_orders(**asked: Any) -> tuple[BrokerOrder, ...]:
        quota.one()
        return orders(**asked)

    monkeypatch.setattr(account, "positions", read_positions)
    monkeypatch.setattr(account, "open_orders", read_orders)
    found = reading.reader.read()
    assert found.positions == (OURS,) and isinstance(found.orders_error, QuotaBusyError)
    assert not quota.slept


# --- ce que la suite de la lecture en fait ----------------------------------------------------------------------------


@pytest.mark.parametrize("error", [UnknownOrdersError(readable=(), unknown=UNKNOWN), UNREADABLE], ids=kind)
def test_an_order_seen_is_never_lost_by_a_later_failure(reading: Reading, error: Exception) -> None:
    """Il a pu ouvrir une position depuis, comme un ordre connu."""
    reading.account.held = ()
    reading.account.orders_error = error
    reading.account.margin_error = later = BrokerError("marge")
    with pytest.raises(UnprovenListError) as caught:
        reading.reader.read()
    assert caught.value.__cause__ is later


@pytest.mark.parametrize("error", ABSENT, ids=kind)
def test_a_missing_list_followed_by_a_failure_says_nothing_of_the_account(reading: Reading, error: Exception) -> None:
    reading.account.held, reading.account.orders_error = (), error
    reading.account.margin_error = later = BrokerError("marge")
    with pytest.raises(BrokerError) as caught:
        reading.reader.read()
    assert caught.value is later


def test_a_used_margin_still_contradicts_an_empty_list_of_positions(reading: Reading) -> None:
    reading.account.held, reading.account.margin = (), Decimal(20)
    reading.account.orders_error = ABSENT[0]
    with pytest.raises(UnprovenListError):
        reading.reader.read()


# --- une panne plus large ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "error",
    [
        BrokerConnectionError("liaison"),
        AttestationError("session"),
        NotVerifiedError("compte"),
        WrongThreadError("deux fils"),
    ],
    ids=kind,
)
def test_a_failure_wider_than_the_list_fails_the_reading(reading: Reading, error: Exception) -> None:
    reading.account.orders_error = error
    with pytest.raises(UnprovenListError) as caught:
        reading.reader.read()
    assert caught.value.__cause__ is error
    assert reading.failures.interruption(caught.value) is not None


def test_a_lease_taken_by_another_program_is_never_a_mere_missing_list(reading: Reading) -> None:
    taken = XmFailures(account_ref=A, lease_taken=lambda: True)
    reading.reader._failures = taken
    reading.account.orders_error = QuotaBusyError("occupé")
    with pytest.raises(UnprovenListError) as caught:
        reading.reader.read()
    found = taken.interruption(caught.value)
    assert isinstance(found, ServiceHaltError) and found.reason is Halt.LEASE_TAKEN


def test_an_unforeseen_failure_of_the_orders_keeps_its_name(reading: Reading) -> None:
    reading.account.orders_error = KeyError("défaut")
    with pytest.raises(KeyError):
        reading.reader.read()


# --- ce que les sorties et l'arrêt en font ----------------------------------------------------------------------------


class Listed:
    """La liste des ordres que lit un banc. ``error`` : pourquoi elle n'est pas complète."""

    def __init__(self, bench: Bench, monkeypatch: pytest.MonkeyPatch, error: Exception | None) -> None:
        self.error = error
        read = bench.read
        monkeypatch.setattr(bench, "read", lambda: replace(read(), orders_error=self.error))


@pytest.mark.parametrize("error", [None, ABSENT[0], incomplete()], ids=["complète", "absente", "incomplète"])
def test_only_a_whole_list_lifts_the_doubt_and_ends_the_cancellations(
    monkeypatch: pytest.MonkeyPatch, error: Exception | None
) -> None:
    bench = Bench()
    Listed(bench, monkeypatch, error)
    assert bench.look()  # les sorties sont décidées dans les trois cas
    assert (ExitDoubt.ORDERS_UNREAD in bench.exits.doubts()) is (error is not None)
    assert bench.exits.cancel_resting_orders() is (error is None)


def test_a_failed_cancellation_beside_an_unknown_order_is_still_a_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """Seul le manque de la liste ne compte pas comme une sortie non décidée."""
    bench = Bench()
    Listed(bench, monkeypatch, incomplete())
    monkeypatch.setattr(bench.cancels, "decide", lambda orders, *, stopping: False)
    assert bench.look() is False


@pytest.mark.parametrize("error", [ABSENT[0], incomplete()], ids=["absente", "incomplète"])
def test_a_stop_that_may_leave_positions_open_also_waits_for_the_whole_list(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    case = Case()
    loop, listed = Running(case).loop, Listed(case.bench, monkeypatch, error)

    def one_pass() -> Ended | None:
        case.bench.later(2)
        return loop.run_once().ended

    loop.allow_left_open(frozenset(one.ticket for one in case.bench.held))
    loop.request_stop()
    assert [one_pass() for _ in range(4)] == [None] * 4
    listed.error = None
    assert one_pass() == Ended(kind=EndKind.POSITIONS_LEFT)
