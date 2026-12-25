"""Une liste de positions rendue, mais dont la lecture échoue ensuite (``runtime.xm_reading``).

Elle porte son propre nom si elle montre une position ou un ordre, ou si rien ne prouve qu'elle est vide : le compte ne
peut plus être cru vide. Toute autre lecture manquée ne dit rien du compte, et garde son erreur.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from decimal import Decimal

import pytest

from tests.factories import NOW
from tests.unit.test_mt5_reconcile import order
from tests.unit.test_runtime_xm_reading import OURS, A, Account
from traderia.control_service.xm_loop import TerminalLostError
from traderia.core.ports import (
    BrokerAccountInfo,
    BrokerDisconnectedError,
    BrokerError,
    BrokerOrder,
    BrokerTerminalInfo,
    FixedClock,
)
from traderia.mt5.attested_positions import UnprovenReadingError
from traderia.mt5.errors import AttestationError
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_reading import AccountReader, UnprovenListError

pytestmark = pytest.mark.unit


class Failing(Account):
    """Le même compte : sa liaison au serveur peut se couper, et chaque lecture qui suit la liste peut échouer."""

    def __init__(self) -> None:
        super().__init__()
        self.resting = ()
        self.linked = True
        self.margin_error: Exception | None = None
        self.orders_error: Exception | None = None

    def account_info(self) -> BrokerAccountInfo:
        if self.margin_error is not None:
            raise self.margin_error
        return super().account_info()

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        if self.orders_error is not None:
            raise self.orders_error
        return super().open_orders(symbol=symbol, magic=magic, comment=comment)

    def terminal_info(self) -> BrokerTerminalInfo:
        return replace(super().terminal_info(), connected=self.linked)


class Reading:
    def __init__(self) -> None:
        self.account, self.generation = Failing(), 3
        self.failures = XmFailures(account_ref=A, lease_taken=lambda: False)
        self.reader = AccountReader(
            self.account,
            account_ref=A,
            lease=lambda: self.generation,
            entries=tuple,
            clock=FixedClock(NOW),
            monotonic=lambda: 1000.0,
            failures=self.failures,
        )


@pytest.fixture
def reading() -> Reading:
    return Reading()


def margin_without_position(reading: Reading) -> None:
    reading.account.held = ()


def link_lost_on_an_empty_list(reading: Reading) -> None:
    reading.account.held, reading.account.margin = (), Decimal(0)
    link_lost_during_the_reading(reading)


def ticket_twice(reading: Reading) -> None:
    reading.account.held = (OURS, OURS)


def link_lost_during_the_reading(reading: Reading) -> None:
    def cut() -> None:
        reading.account.linked = False

    reading.account.after_positions = cut


def another_account(reading: Reading) -> None:
    reading.account.ref = "autre"


def lease_taken_during_the_reading(reading: Reading) -> None:
    def taken() -> None:
        reading.generation = 4

    reading.account.after_positions = taken


@pytest.mark.parametrize(
    "doubt",
    [
        margin_without_position,
        ticket_twice,
        link_lost_during_the_reading,
        link_lost_on_an_empty_list,
        lease_taken_during_the_reading,
        another_account,
    ],
)
def test_a_list_that_nothing_proves_has_its_own_name(reading: Reading, doubt: Callable[[Reading], None]) -> None:
    doubt(reading)
    with pytest.raises(UnprovenReadingError) as caught:
        reading.reader.read()
    assert type(caught.value) is UnprovenListError


LATER = [BrokerError("courtier"), QuotaBusyError("occupé"), BrokerDisconnectedError("terminal")]


WIDER = [BrokerDisconnectedError("terminal")]
"""Parmi ces trois pannes, la seule qui dépasse la liste des ordres : les deux autres laissent la lecture valable."""


def kind(error: Exception) -> str:
    return type(error).__name__


@pytest.mark.parametrize("error", LATER, ids=kind)
def test_a_position_seen_is_never_lost_by_a_later_failure(reading: Reading, error: Exception) -> None:
    reading.account.margin_error = error
    with pytest.raises(UnprovenListError) as caught:
        reading.reader.read()
    assert caught.value.__cause__ is error


@pytest.mark.parametrize("error", WIDER, ids=kind)
def test_a_position_seen_is_never_lost_by_unread_orders(reading: Reading, error: Exception) -> None:
    reading.account.orders_error = error
    with pytest.raises(UnprovenListError) as caught:
        reading.reader.read()
    assert caught.value.__cause__ is error


@pytest.mark.parametrize("error", LATER, ids=kind)
def test_an_order_seen_is_never_lost_either(reading: Reading, error: Exception) -> None:
    """Il a pu ouvrir une position depuis."""
    reading.account.held, reading.account.resting = (), (order(5, done=False),)
    reading.account.margin_error = error
    with pytest.raises(UnprovenListError) as caught:
        reading.reader.read()
    assert caught.value.__cause__ is error


def test_the_loop_still_knows_that_the_terminal_is_lost(reading: Reading) -> None:
    reading.account.margin_error = BrokerDisconnectedError("terminal")
    with pytest.raises(UnprovenListError) as caught:
        reading.reader.read()
    assert isinstance(reading.failures.interruption(caught.value), TerminalLostError)


# --- ce qui ne dit rien du compte ---


@pytest.mark.parametrize("error", LATER, ids=kind)
def test_an_empty_list_followed_by_a_failure_keeps_that_error(reading: Reading, error: Exception) -> None:
    """Une panne ne contredit pas un compte vide : elle empêche seulement de le prouver cette fois."""
    reading.account.held, reading.account.margin_error = (), error
    with pytest.raises(type(error)) as caught:
        reading.reader.read()
    assert caught.value is error


@pytest.mark.parametrize("error", WIDER, ids=kind)
def test_an_empty_list_followed_by_unread_orders_keeps_that_error(reading: Reading, error: Exception) -> None:
    reading.account.held, reading.account.orders_error = (), error
    with pytest.raises(type(error)) as caught:
        reading.reader.read()
    assert caught.value is error


def test_an_unforeseen_failure_is_never_renamed(reading: Reading) -> None:
    """La boucle verrouille les entrées pour elle, et ne le ferait pas pour une lecture non prouvée."""
    reading.account.margin_error = KeyError("défaut")
    with pytest.raises(KeyError):
        reading.reader.read()


def renewed(reading: Reading) -> None:
    reading.account.before_attest = lambda: setattr(reading.account, "session_epoch", 2)


def test_a_session_renewed_after_a_position_was_seen_says_both(reading: Reading) -> None:
    renewed(reading)
    with pytest.raises(UnprovenListError) as caught:
        reading.reader.read()
    assert isinstance(caught.value.__cause__, AttestationError)
    assert isinstance(reading.failures.interruption(caught.value), TerminalLostError)


def test_a_session_renewed_on_an_empty_list_says_nothing_of_the_account(reading: Reading) -> None:
    reading.account.held, reading.account.margin = (), Decimal(0)
    renewed(reading)
    with pytest.raises(AttestationError) as caught:
        reading.reader.read()
    assert not isinstance(caught.value, UnprovenListError)


def test_a_link_already_down_keeps_the_common_name(reading: Reading) -> None:
    reading.account.linked = False
    with pytest.raises(UnprovenReadingError) as caught:
        reading.reader.read()
    assert type(caught.value) is UnprovenReadingError
