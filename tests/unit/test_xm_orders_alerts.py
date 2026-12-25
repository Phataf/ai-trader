"""Ce que la boucle XM dit au propriétaire quand la liste des ordres en attente n'est pas complète, ou quand plus aucune
sortie ne se décide.

Vrais : la boucle, ses étapes, la lecture du compte, les sorties et les alertes. Fictifs : le terminal, la base et
l'envoi.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from itertools import cycle, islice

import pytest
from structlog.testing import capture_logs

from tests.unit.test_control_service_emergency_exits import CLOSE_ALL
from tests.unit.test_mt5_reconcile import order
from tests.unit.test_runtime_exit_sending import events
from tests.unit.test_runtime_xm_exits import BARE, OURS, A
from tests.unit.test_xm_loop_without_orders import (
    ABSENT,
    INCOMPLETE,
    STRANGE,
    Whole,
    kind,
    unknown,
    with_the_true_reading,
)
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.control_service.xm_loop import BaseLostError
from traderia.core.ports import BrokerDisconnectedError, BrokerError
from traderia.mt5.errors import UnknownOrder

pytestmark = pytest.mark.unit

MINUTE, FIVE_MINUTES = 30, 150  # en passages de deux secondes
AT_ONCE = [UnknownOrder.STOP_LIMIT, UnknownOrder.OTHER]
AFTER_A_MINUTE = [UnknownOrder.CLOSE_BY, UnknownOrder.CHANGING]


@pytest.fixture
def whole(monkeypatch: pytest.MonkeyPatch) -> Whole:
    return with_the_true_reading(monkeypatch)


@pytest.mark.parametrize("why", AT_ONCE)
def test_an_order_to_withdraw_by_hand_is_said_at_once(whole: Whole, why: UnknownOrder) -> None:
    whole.passes(3)
    whole.terminal.orders_error = unknown(why)
    with capture_logs() as logs:
        whole.passes(3)
    [entry] = events(logs, "xm_reading.orders_unknown")
    assert entry["log_level"] == "critical" and entry["account_ref"] == A
    assert list(entry["order_tickets"]) == [STRANGE] and list(entry["why"]) == [why]


@pytest.mark.parametrize("why", AT_ONCE)
def test_an_order_to_withdraw_by_hand_is_repeated_under_one_name(whole: Whole, why: UnknownOrder) -> None:
    whole.passes(3)
    whole.terminal.orders_error = unknown(why)
    with capture_logs() as logs:
        whole.passes(FIVE_MINUTES + 2)
    assert len(events(logs, "xm_reading.orders_unknown")) == 2
    assert events(logs, "xm_reading.orders_unread") == []


@pytest.mark.parametrize(
    ("error", "tickets"),
    [*((error, []) for error in ABSENT), *((unknown(why), [STRANGE]) for why in AFTER_A_MINUTE)],
)
def test_a_list_not_whole_for_a_minute_is_said_then_repeated(
    whole: Whole, error: Exception, tickets: list[int]
) -> None:
    whole.passes(3)
    whole.terminal.orders_error = error
    with capture_logs() as logs:
        whole.passes(MINUTE)
        assert events(logs, "xm_reading.orders_unread") == []
        whole.passes(2)
        [entry] = events(logs, "xm_reading.orders_unread")
        whole.passes(FIVE_MINUTES)
    assert entry["log_level"] == "critical" and list(entry["order_tickets"]) == tickets
    assert entry["waited_seconds"] >= 60
    assert entry["error_type"] == type(error).__name__  # la base ou le courtier : la suite à donner diffère
    assert len(events(logs, "xm_reading.orders_unread")) == 2
    assert events(logs, "xm_reading.orders_unknown") == []


def test_causes_that_change_share_one_minute(whole: Whole) -> None:
    """Ni une autre cause, ni un passage interrompu ne remet le compteur à zéro."""
    causes = [*ABSENT, *(unknown(why) for why in AFTER_A_MINUTE), BrokerDisconnectedError("terminal")]
    whole.passes(3)
    with capture_logs() as logs:
        for error in islice(cycle(causes), 2 * MINUTE):
            whole.terminal.orders_error = error
            whole.one_pass()
    assert len(events(logs, "xm_reading.orders_unread")) == 1


@pytest.mark.parametrize("error", [ABSENT[0], unknown(UnknownOrder.STOP_LIMIT)], ids=kind)
def test_the_end_is_said_once_and_only_after_an_alert(whole: Whole, error: Exception) -> None:
    whole.passes(3)
    with capture_logs() as logs:
        whole.terminal.orders_error = BrokerError("un instant")
        whole.passes(3)
        whole.terminal.orders_error = None
        whole.passes(3)
        assert events(logs, "xm_reading.orders_read_again") == []
        whole.terminal.orders_error = error
        whole.passes(MINUTE + 2)
        whole.terminal.orders_error = None
        whole.passes(3)
    [entry] = events(logs, "xm_reading.orders_read_again")
    assert entry["log_level"] == "info"


@pytest.mark.parametrize("error", ABSENT + INCOMPLETE, ids=kind)
def test_exits_that_are_decided_are_never_said_not_to_be(whole: Whole, error: Exception) -> None:
    whole.terminal.orders_error, whole.bench.stops.level = error, CLOSE_ALL
    with capture_logs() as logs:
        whole.passes(2 * MINUTE)
    assert events(logs, "xm_exits.not_decided") == []


@pytest.mark.parametrize("before", [0, 3], ids=["jamais", "plus"])
def test_exits_not_decided_for_a_minute_are_said(whole: Whole, before: int) -> None:
    """Compté depuis la dernière décision, ou depuis le démarrage s'il n'y en a encore eu aucune."""
    whole.passes(before)
    whole.terminal.positions_error = BrokerError("positions")
    with capture_logs() as logs:
        whole.passes(MINUTE - 1)
        assert events(logs, "xm_exits.not_decided") == []
        whole.passes(2)
        [entry] = events(logs, "xm_exits.not_decided")
        whole.terminal.positions_error = None
        whole.passes(3)
    assert entry["log_level"] == "critical" and entry["account_ref"] == A
    assert len(events(logs, "xm_exits.decided_again")) == 1


# --- une coupure ------------------------------------------------------------------------------------------------------


def terminal_lost(whole: Whole) -> None:
    whole.terminal.positions_error = BrokerDisconnectedError("terminal")


def internet_cut(whole: Whole) -> None:
    whole.terminal.linked = False


def base_lost(whole: Whole) -> None:
    whole.fails["lease_beat"] = BaseLostError("liaison")


CUTS = pytest.mark.parametrize("cut", [terminal_lost, internet_cut, base_lost])


@pytest.fixture
def told(whole: Whole) -> Whole:
    """Les sorties savent si la liaison au serveur est prouvée."""

    def proven() -> bool:
        return whole.terminal.linked and whole.terminal.positions_error is None

    whole.bench.exits._parts = replace(whole.bench.exits._parts, link_proven=proven)
    return whole


@CUTS
def test_a_close_in_the_book_is_said_overdue_during_the_cut(told: Whole, cut: Callable[[Whole], None]) -> None:
    told.passes(3)
    told.terminal.holds(BARE)
    told.passes(3)
    assert told.tickets_due() == {BARE.ticket}
    cut(told)
    with capture_logs() as logs:
        told.passes(MINUTE + 2)
    [entry] = events(logs, "exit_alert.overdue")
    assert entry["log_level"] == "critical" and entry["position_ticket"] == BARE.ticket


@CUTS
def test_a_close_due_since_the_cut_is_known_by_this_alert_alone(told: Whole, cut: Callable[[Whole], None]) -> None:
    """Un arrêt d'urgence posé pendant la coupure : la position doit se fermer, et le carnet ne peut pas l'apprendre."""
    told.terminal.holds(OURS)
    told.passes(3)
    cut(told)
    told.bench.stops.level = CLOSE_ALL
    with capture_logs() as logs:
        told.passes(MINUTE + 2)
    assert told.tickets_due() == set() and events(logs, "exit_alert.overdue") == []
    assert len(events(logs, "xm_exits.not_decided")) == 1


@pytest.mark.parametrize("cut", [terminal_lost, internet_cut])
def test_a_program_started_during_the_cut_says_it_too(told: Whole, cut: Callable[[Whole], None]) -> None:
    """Rien n'a encore prouvé le compte vide."""
    cut(told)
    with capture_logs() as logs:
        told.passes(MINUTE + 2)
    assert len(events(logs, "xm_exits.not_decided")) == 1


@CUTS
def test_a_book_not_read_never_counts_as_nothing_due(told: Whole, cut: Callable[[Whole], None]) -> None:
    told.believed_empty()
    exits, bench = told.bench.exits, told.bench
    unread = ExitRecovery(bench.store, bench.clock, accounts=frozenset({A}))
    exits._parts = replace(exits._parts, recovery=unread)
    cut(told)
    with capture_logs() as logs:
        told.passes(MINUTE + 2)
    assert exits.due() is None and len(events(logs, "xm_exits.not_decided")) == 1


@CUTS
def test_an_empty_account_is_left_to_the_alert_of_the_cut_and_the_count_goes_on(
    told: Whole, cut: Callable[[Whole], None]
) -> None:
    told.believed_empty()
    cut(told)
    with capture_logs() as logs:
        told.passes(2 * MINUTE)
        assert events(logs, "xm_exits.not_decided") == []
        told.fails.clear()
        told.terminal.linked, told.terminal.positions_error = True, None
        told.terminal.margin_error = BrokerError("marge")  # la liaison est revenue, et rien ne se décide
        told.passes(1)
    assert len(events(logs, "xm_exits.not_decided")) == 1


@CUTS
def test_an_order_waiting_without_any_position_is_not_an_empty_account(
    told: Whole, cut: Callable[[Whole], None]
) -> None:
    """Il peut s'exécuter pendant la coupure."""
    told.believed_empty()
    told.terminal.resting = (order(20, done=False),)
    told.passes(2)
    cut(told)
    with capture_logs() as logs:
        told.passes(MINUTE + 2)
    assert len(events(logs, "xm_exits.not_decided")) == 1


def test_a_link_nobody_reads_hides_nothing(whole: Whole) -> None:
    """La pièce oubliée au montage : une alerte de trop, jamais un silence."""
    whole.believed_empty()
    internet_cut(whole)
    with capture_logs() as logs:
        whole.passes(MINUTE + 2)
    assert len(events(logs, "xm_exits.not_decided")) == 1
