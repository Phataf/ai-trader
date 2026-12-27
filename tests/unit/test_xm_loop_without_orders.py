"""La liste des ordres en attente manque ou montre un ordre inconnu : les sorties continuent, à travers la vraie boucle.

Les entrées restent fermées, un arrêt demandé ne finit pas, et le compte ne se prouve pas vide. Vrais : la boucle, ses
étapes, la lecture du compte et les sorties. Fictifs : le terminal, la base et l'envoi, qui est un compteur.
"""

from __future__ import annotations

from dataclasses import replace
from decimal import Decimal

import pytest
from sqlalchemy.exc import OperationalError

from tests.unit.test_control_service_emergency_exits import CLOSE_ALL
from tests.unit.test_exit_alerts import RefusedError
from tests.unit.test_mt5_reconcile import order
from tests.unit.test_runtime_xm_exits import BARE, BY_HAND, OURS, A
from tests.unit.test_runtime_xm_reading import Account
from tests.unit.test_xm_empty_account_doubted import FLAT, PROOF_PASSES, Photographed
from traderia.control_service.loop import Intake
from traderia.control_service.xm_loop import XmState
from traderia.core.ports import (
    BrokerAccountInfo,
    BrokerDisconnectedError,
    BrokerError,
    BrokerOrder,
    BrokerPosition,
    BrokerTerminalInfo,
)
from traderia.mt5.errors import UnknownOrder, UnknownOrdersError
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.mt5.rate_limit import BudgetJournalError
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_reading import AccountReader
from traderia.storage.db.budget import SharedBudgetUnavailableError

pytestmark = pytest.mark.unit

STRANGE = 21


def unknown(why: UnknownOrder, *readable: BrokerOrder) -> UnknownOrdersError:
    """Seul sur le compte, sauf mention : aucun ordre lu ne dit à sa place que le compte n'est pas vide."""
    return UnknownOrdersError(readable=readable, unknown={STRANGE: why})


def not_counted(refused: type[Exception], sqlstate: str | None) -> Exception:
    """La base n'écrit pas le quota : l'appel n'a pas eu lieu."""
    error = refused("quota")
    error.__cause__ = OperationalError("SELECT 1", {}, RefusedError(sqlstate))
    return error


TOO_SLOW = "57014"
SLOW = [not_counted(refused, TOO_SLOW) for refused in (SharedBudgetUnavailableError, BudgetJournalError)]
ABSENT = [BrokerError("lecture"), QuotaBusyError("occupé"), *SLOW]
INCOMPLETE: list[Exception] = [*(unknown(why) for why in UnknownOrder), ValueError("valeur illisible")]
"""Un ordre a été montré, sans pouvoir se lire."""
BESIDE_ANOTHER = [unknown(why, order(20, done=False)) for why in UnknownOrder]


def kind(error: Exception) -> str:
    if isinstance(error, UnknownOrdersError):
        return error.unknown[STRANGE].value
    return type(error).__name__


class Terminal(Account):
    def __init__(self) -> None:
        super().__init__()
        self.resting = ()
        self.linked = True
        self.orders_error: Exception | None = None
        self.positions_error: Exception | None = None
        self.margin_error: Exception | None = None
        self.holds()

    def holds(self, *held: BrokerPosition) -> None:
        self.held, self.margin = held, Decimal(20 if held else 0)

    def positions(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerPosition, ...]:
        if self.positions_error is not None:
            raise self.positions_error
        return super().positions(symbol=symbol, magic=magic, comment=comment)

    def open_orders(
        self, *, symbol: str | None = None, magic: int | None = None, comment: str | None = None
    ) -> tuple[BrokerOrder, ...]:
        if self.orders_error is not None:
            raise self.orders_error
        return super().open_orders(symbol=symbol, magic=magic, comment=comment)

    def account_info(self) -> BrokerAccountInfo:
        if self.margin_error is not None:
            raise self.margin_error
        return super().account_info()

    def terminal_info(self) -> BrokerTerminalInfo:
        return replace(super().terminal_info(), connected=self.linked)


class Whole(Photographed):
    def __init__(self) -> None:
        super().__init__()
        self.terminal = Terminal()
        self.reader = AccountReader(
            self.terminal,
            account_ref=A,
            lease=lambda: 1,
            entries=lambda: self.bench.entries,
            clock=self.bench.clock,
            monotonic=self.bench.monotonic,
            failures=XmFailures(account_ref=A, lease_taken=lambda: False),
        )

    def tickets_due(self) -> set[int | None]:
        return {due.position_ticket for due in self.bench.due()}


def with_the_true_reading(monkeypatch: pytest.MonkeyPatch) -> Whole:
    account = Whole()
    monkeypatch.setattr(account.bench, "read", account.reader.read)
    return account


@pytest.fixture
def whole(monkeypatch: pytest.MonkeyPatch) -> Whole:
    return with_the_true_reading(monkeypatch)


# --- les sorties continuent -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("error", ABSENT + INCOMPLETE, ids=kind)
def test_a_position_without_a_stop_is_closed(whole: Whole, error: Exception) -> None:
    whole.passes(3)
    whole.terminal.holds(BARE)
    whole.terminal.orders_error = error
    whole.passes(3)
    assert whole.tickets_due() == {BARE.ticket} and whole.bench.tries > 0


@pytest.mark.parametrize("error", ABSENT + INCOMPLETE, ids=kind)
def test_the_emergency_stop_closes_and_the_exits_are_said_examined(whole: Whole, error: Exception) -> None:
    """Le gardien ne prend pas le relais pour cette seule cause."""
    whole.passes(3)
    whole.terminal.holds(OURS, BY_HAND)
    whole.terminal.orders_error, whole.bench.stops.level = error, CLOSE_ALL
    whole.passes(3)
    assert whole.tickets_due() == {OURS.ticket, BY_HAND.ticket} and whole.bench.tries > 0
    assert whole.loop.view.exits_examined
    assert whole.loop.view.state is XmState.EXITS_ONLY


@pytest.mark.parametrize("error", ABSENT, ids=kind)
def test_orders_not_read_are_never_said_to_be_none(whole: Whole, error: Exception) -> None:
    whole.passes(3)
    whole.bench.cancels.asked.clear()
    whole.terminal.orders_error, whole.bench.stops.level = error, CLOSE_ALL
    whole.passes(3)
    assert whole.bench.cancels.asked == []
    assert whole.loop.view.exits_examined


@pytest.mark.parametrize("error", ABSENT, ids=kind)
def test_a_requested_stop_is_never_told_there_is_no_order(whole: Whole, error: Exception) -> None:
    whole.passes(3)
    whole.loop.request_stop()
    whole.bench.cancels.asked.clear()
    whole.terminal.orders_error = error
    whole.passes(3)
    assert whole.bench.cancels.asked == []


@pytest.mark.parametrize("error", BESIDE_ANOTHER, ids=kind)
def test_the_orders_that_were_read_can_still_be_cancelled(whole: Whole, error: Exception) -> None:
    whole.passes(3)
    whole.bench.cancels.asked.clear()
    whole.terminal.orders_error, whole.bench.stops.level = error, CLOSE_ALL
    whole.passes(1)
    assert whole.bench.cancels.asked == [(1, False)]


# --- ce qui reste fermé -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("error", ABSENT + INCOMPLETE, ids=kind)
def test_no_entry_until_the_list_is_whole_again(whole: Whole, error: Exception) -> None:
    whole.believed_empty()
    whole.terminal.orders_error, whole.intents = error, [Intake.TAKEN]
    whole.passes(3)
    assert whole.intents == [Intake.TAKEN]
    whole.terminal.orders_error = None
    whole.passes(2)
    assert whole.intents == []


@pytest.mark.parametrize("error", ABSENT + INCOMPLETE, ids=kind)
def test_a_stop_waits_for_the_whole_list(whole: Whole, error: Exception) -> None:
    whole.believed_empty()
    whole.loop.request_stop()
    whole.terminal.orders_error = error
    assert whole.passes(2 * PROOF_PASSES) == [None] * (2 * PROOF_PASSES)
    whole.terminal.orders_error = None
    assert next(filter(None, (whole.one_pass() for _ in range(PROOF_PASSES)))) == FLAT


@pytest.mark.parametrize("error", ABSENT, ids=kind)
def test_a_missing_list_does_not_undo_the_proof_of_an_empty_account(whole: Whole, error: Exception) -> None:
    whole.believed_empty()
    whole.terminal.orders_error = error
    whole.passes(3)
    assert whole.locks_in_a_long_outage() == 0


@pytest.mark.parametrize("error", ABSENT, ids=kind)
def test_a_list_missing_from_the_start_proves_nothing(whole: Whole, error: Exception) -> None:
    whole.terminal.orders_error = error
    whole.passes(2 * PROOF_PASSES)
    assert whole.locks_in_a_long_outage() == 1


@pytest.mark.parametrize("error", INCOMPLETE, ids=kind)
def test_an_order_shown_undoes_the_proof(whole: Whole, error: Exception) -> None:
    whole.believed_empty()
    whole.terminal.orders_error = error
    whole.passes(3)
    assert whole.locks_in_a_long_outage() == 1


@pytest.mark.parametrize("error", SLOW, ids=kind)
def test_a_base_still_too_slow_after_the_orders_fails_the_whole_reading(whole: Whole, error: Exception) -> None:
    """La marge n'est pas relue : rien ne prouve la liste des positions."""
    whole.passes(3)
    whole.terminal.holds(BARE)
    whole.terminal.orders_error = whole.terminal.margin_error = error
    whole.passes(3)
    assert whole.loop.view.state is XmState.EXITS_ONLY and not whole.loop.view.exits_examined
    assert whole.bench.tries == 0


@pytest.mark.parametrize(
    ("error", "state"),
    [
        (BrokerDisconnectedError("terminal"), XmState.RESUMING),
        (not_counted(SharedBudgetUnavailableError, None), XmState.BASE_LOST),
    ],
    ids=["terminal", "base"],
)
def test_a_wider_failure_still_interrupts_the_pass(whole: Whole, error: Exception, state: XmState) -> None:
    whole.passes(3)
    whole.terminal.holds(BARE)
    whole.terminal.orders_error = error
    whole.passes(3)
    assert whole.loop.view.state is state and not whole.loop.view.exits_examined
    assert whole.bench.tries == 0
