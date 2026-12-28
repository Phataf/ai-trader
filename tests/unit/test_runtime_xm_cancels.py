"""Annuler les ordres d'ouverture en attente d'un compte XM, sur ``FakeBroker`` (ADR 0058, § 8 et 10).

Vrais : la règle, la signature, le répartiteur, la preuve du sort d'un ordre et le courtier factice. Fictifs : la base
et le journal. Résultat ``SIMULATED``, qui ne mesure rien et ne prouve rien sur XM.
"""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import nullcontext
from datetime import datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.control_path_support import MAGIC, RING, Path
from tests.fake_broker_support import GOLD, LOGIN, SERVER
from traderia.control.commands import AccountBinding, CommandSettings
from traderia.control.exit_issuance import ExitRefusal, ExitRefusedError, ExitRequest, assemble_exit_command
from traderia.control.proof_schedule import ProofSchedule
from traderia.control_service.exit_alerts import WaitCause
from traderia.control_service.loop import DueExit
from traderia.control_service.resting_orders import RestingOrders
from traderia.control_service.xm_loop import ExitAct
from traderia.core.contracts import ManagementCommand, SymbolSpec, TradingMode
from traderia.core.contracts.enums import CommandStatus, ManagementReason
from traderia.core.ids import uuid7
from traderia.core.ports import (
    BrokerDeal,
    BrokerDisconnectedError,
    BrokerError,
    BrokerOrder,
    BrokerOrderType,
    BrokerPosition,
    BrokerRequest,
    DealReasonRaw,
    OrderState,
    TradeAction,
    TradeRetcode,
)
from traderia.core.signing import SignatureError
from traderia.mt5.errors import UnknownOrder, UnknownOrdersError
from traderia.mt5.fake_broker import FakeBroker, ForceRetcode, LoseResponse, Timeout
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.runtime.opening_wait import OpeningWait
from traderia.runtime.xm_cancels import XmCancels
from traderia.runtime.xm_failures import XmFailures
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

R, S = ManagementReason, CommandStatus
VOLUME = Decimal("0.02")
PASS = 1.0  # secondes
SAID = {R.PENDING_EXPIRY: "annulé à l'arrêt demandé", R.KILL_SWITCH: "annulé sous l'arrêt d'urgence"}


class Issuer:
    """L'émetteur, sans base : la vraie signature, et ce qu'elle refuse."""

    def __init__(self, bench: Bench, stop_id: UUID | None = None) -> None:
        self._bench = bench
        self._stop_id = stop_id

    def issue(
        self,
        request: ExitRequest,
        *,
        positions: Sequence[BrokerPosition],
        orders: Sequence[BrokerOrder],
        spec: SymbolSpec | None,
        positions_as_of: datetime,
        now: datetime,
    ) -> ManagementCommand:
        if self._bench.signing_error is not None:
            raise self._bench.signing_error
        command = assemble_exit_command(
            request,
            positions=positions,
            orders=orders,
            spec=spec,
            binding=AccountBinding(
                account_ref=self._bench.path.account_ref,
                mode=TradingMode.DEMO,
                expected_login=LOGIN,
                expected_server=SERVER,
                magic=MAGIC,
            ),
            keyring=RING,
            now=now,
            settings=CommandSettings(),
            stop_id=self._stop_id,
        )
        self._bench.asked.append("signature")
        self._bench.signed.append(command)
        self._bench.path.journal.add(command)
        return command


class Watched:
    """Le courtier factice, dont une lecture peut manquer."""

    def __init__(self, broker: FakeBroker, asked: list[str]) -> None:
        self._broker = broker
        self._asked = asked
        self.orders_error: Exception | None = None
        self.history_error: Exception | None = None
        self.late = False  # l'historique ne montre pas encore l'ordre
        self.by_setup = False  # il choisit les ordres par leur heure de pose, et non de fin
        self.histories: list[tuple[int, int]] = []
        self.deals = 0
        self.deals_error: Exception | None = None

    def open_orders(self, **_: Any) -> tuple[BrokerOrder, ...]:
        self._asked.append("ordres")
        if self.orders_error is not None:
            raise self.orders_error
        return self._broker.open_orders()

    def history_orders(self, start: int, end: int, **_: Any) -> tuple[BrokerOrder, ...]:
        self._asked.append("historique")
        self.histories.append((start, end))
        if self.history_error is not None:
            raise self.history_error
        if self.late:
            return ()
        if not self.by_setup:
            return self._broker.history_orders(start, end)
        past = self._broker.history_orders(0, end)
        return tuple(one for one in past if start * 1000 <= one.setup_time_msc < end * 1000)

    def history_deals(self, start: int, end: int) -> tuple[BrokerDeal, ...]:
        self.deals += 1
        if self.deals_error is not None:
            raise self.deals_error
        return self._broker.history_deals(start, end)


class Bench:
    def __init__(self) -> None:
        self.path = Path()
        self.signed: list[ManagementCommand] = []
        self.stopping, self.emergency = False, False
        self.stop_id: UUID | None = uuid7()
        self.signing_error: Exception | None = None
        self.instead: CommandStatus | WaitCause | None = None  # ce que rend l'envoi quand rien ne part
        self.held, self.room = False, True
        self.lease: list[bool] = []  # réponses à venir de ``LeaseInHand.ready`` ; épuisées, le bail est prouvé
        self.asked: list[str] = []  # dans l'ordre : bail demandé, ordres ou historique lus, annulation signée
        self.broker = Watched(self.path.broker, self.asked)
        self.acts: list[ExitAct] = []
        self.opening = OpeningWait(lambda _symbol: True)
        self.hidden = False  # la liste des positions est en retard
        self.restart()

    def restart(self) -> None:
        """Un programme neuf : même base, même courtier, aucune mémoire."""
        self.stopping = False
        self.cancels = XmCancels(
            RestingOrders(
                account_ref=self.path.account_ref,
                magic=MAGIC,
                emergency=lambda: self.emergency,
                signed=lambda: self.signed,
                clock=self.path.clock,
                monotonic=self.monotonic,
            ),
            account_ref=self.path.account_ref,
            broker=self.broker,
            positions=lambda: () if self.hidden else self.path.broker.positions(),
            signed=lambda: self.signed,
            read=self.path.journal.moves.get,
            issuer=Issuer(self),
            under_the_stop=lambda: None if self.stop_id is None else Issuer(self, self.stop_id),
            send=self.send,
            apply=lambda command, settlement: self.path.dispatcher().apply(command, settlement),
            clock=self.path.clock,
            schedule=ProofSchedule(self.monotonic),
            opening=self.opening,
            room=lambda: self.room,
            lease_ready=self.lease_ready,
            brief=nullcontext,
            failures=XmFailures(account_ref=self.path.account_ref, lease_taken=lambda: False),
            monotonic=self.monotonic,
        )

    def monotonic(self) -> float:
        return self.path.clock.now().timestamp()

    def lease_ready(self) -> bool:
        self.asked.append("bail")
        return self.lease.pop(0) if self.lease else True

    def send(self, command: ManagementCommand) -> CommandStatus | WaitCause | None:
        return self.instead if self.held else self.path.dispatcher().dispatch(command)

    def rest(self, *, magic: int = MAGIC) -> int:
        """Pose un achat à cours limité, loin sous le prix."""
        placed = self.path.broker.send(
            BrokerRequest(
                action=TradeAction.PENDING,
                symbol=GOLD,
                order_type=BrokerOrderType.BUY_LIMIT,
                volume=VOLUME,
                price=Decimal("1900.00"),
                stop_loss=Decimal("1890.00"),
                take_profit=None,
                magic=magic,
                comment="essai",
            )
        )
        assert placed.known_retcode is TradeRetcode.PLACED and placed.order_ticket is not None
        return placed.order_ticket

    def run(self, passes: int = 1) -> None:
        """Lire, décider, puis faire partir ce qui est dû ou chercher le sort d'un ordre disparu."""
        for _ in range(passes):
            self.path.quote("2000.00", after=PASS)
            self.cancels.decide(self.path.broker.open_orders(), stopping=self.stopping)
            self.acts = [self.cancels.act(due) for due in self.cancels.due()]

    def fill(self, ticket: int, volume: Decimal = VOLUME) -> None:
        """Le serveur exécute l'ordre, en tout ou en partie. Le reste, s'il y en a un, attend encore."""
        server = self.path.broker
        order = server._orders[ticket]
        order.volume_current -= volume
        if order.volume_current:
            order.state = OrderState.PARTIAL
        else:
            server._finish_order(server._orders.pop(ticket), OrderState.FILLED)
        server._open_position(order, volume, order.price_open, DealReasonRaw.EXPERT)

    def position_over(self, ticket: int) -> None:
        """Le stop de la position ouverte par cet ordre l'a fermée."""
        server = self.path.broker
        server._close_by_server(server._positions[ticket], Decimal("1890.00"), DealReasonRaw.SL, "")

    def left(self) -> set[int]:
        return {order.ticket for order in self.path.broker.open_orders()}

    def statuses(self) -> list[CommandStatus]:
        return [self.path.journal.moves[one.command_id].status for one in self.signed]


@pytest.fixture
def bench() -> Bench:
    return Bench()


def told(logs: list[Any], event: str) -> list[Any]:
    return [log for log in logs if log["event"] == f"xm_cancels.{event}"]


# --- ce qui part ------------------------------------------------------------------------------------------------------


def test_nothing_leaves_without_a_stop(bench: Bench) -> None:
    ticket = bench.rest()
    bench.run(5)
    assert bench.signed == [] and bench.left() == {ticket}


def test_a_requested_stop_cancels_ours_once_and_leaves_the_others(bench: Bench) -> None:
    ours, foreign = bench.rest(), bench.rest(magic=MAGIC + 1)
    bench.stopping = True
    with capture_logs() as logs:
        bench.run(5)
    assert bench.left() == {foreign}
    (command,) = bench.signed
    assert (command.order_ticket, command.reason) == (ours, R.PENDING_EXPIRY)
    assert bench.statuses() == [S.SENT]
    assert [log["why"] for log in told(logs, "cancelled")] == [SAID[R.PENDING_EXPIRY]]
    assert "expir" not in str(logs).lower()


def test_the_emergency_stop_cancels_every_order_and_cites_it(bench: Bench) -> None:
    tickets = {bench.rest(), bench.rest(magic=MAGIC + 1)}
    bench.emergency = True
    with capture_logs() as logs:
        bench.run(2)
    assert bench.left() == set()
    assert {one.order_ticket for one in bench.signed} == tickets
    assert {(one.reason, one.kill_switch_command_id) for one in bench.signed} == {(R.KILL_SWITCH, bench.stop_id)}
    assert {log["why"] for log in told(logs, "cancelled")} == {SAID[R.KILL_SWITCH]}


def test_without_the_copied_stop_only_the_requested_stop_cancels(bench: Bench) -> None:
    """L'émetteur ordinaire n'est même pas demandé : la ligne dit ce qui manque, la copie de l'arrêt en base."""
    ours, foreign = bench.rest(), bench.rest(magic=MAGIC + 1)
    bench.emergency, bench.stop_id = True, None
    with capture_logs() as logs:
        bench.run()
    assert bench.signed == [] and bench.acts == [ExitAct.BLOCKED, ExitAct.BLOCKED]
    assert {log["order_ticket"] for log in told(logs, "waits_for_the_stop")} == {ours, foreign}
    assert told(logs, "not_signed") == []
    bench.stopping = True
    bench.run()
    assert [one.order_ticket for one in bench.signed] == [ours] and bench.left() == {foreign}


def test_the_rest_of_a_partly_filled_order_is_cancelled(bench: Bench) -> None:
    ticket = bench.rest()
    bench.fill(ticket, VOLUME / 2)
    bench.stopping = True
    with capture_logs() as logs:
        bench.run(3)
    assert bench.left() == set() and bench.statuses() == [S.SENT] and bench.cancels.due() == ()
    assert [log["position_identifiers"] for log in told(logs, "order_filled")] == [[ticket]]


# --- ce qui ne part pas -----------------------------------------------------------------------------------------------


def decided(bench: Bench) -> DueExit:
    bench.stopping = True
    bench.cancels.decide(bench.path.broker.open_orders(), stopping=True)
    (due,) = bench.cancels.due()
    return due


def test_an_order_gone_since_the_reading_signs_nothing(bench: Bench) -> None:
    ticket = bench.rest()
    due = decided(bench)
    bench.fill(ticket)
    assert bench.cancels.act(due) is ExitAct.WAITS and bench.signed == []  # le passage suivant cherche son sort


def test_an_order_that_became_uncertain_is_not_cancelled_blindly(bench: Bench) -> None:
    ticket = bench.rest()
    due = decided(bench)
    bench.path.broker._orders[ticket].state = OrderState.STARTED
    with capture_logs() as logs:
        assert bench.cancels.act(due) is ExitAct.WAITS
    assert bench.signed == [] and [log["order_ticket"] for log in told(logs, "uncertain")] == [ticket]


def test_an_unread_list_is_a_wait_and_a_lost_terminal_is_not(bench: Bench) -> None:
    bench.rest()
    due = decided(bench)
    with capture_logs() as logs:
        for error in (QuotaBusyError("quota"), BrokerError("liste refusée"), ValueError("valeur illisible")):
            bench.broker.orders_error = error
            assert bench.cancels.act(due) is ExitAct.WAITS
    assert [log["what"] for log in told(logs, "orders_unread")] == ["BrokerError", "ValueError"]
    bench.broker.orders_error = BrokerDisconnectedError("terminal perdu")
    with pytest.raises(BrokerDisconnectedError):  # ``XmExits`` interrompt alors la boucle
        bench.cancels.act(due)
    assert bench.signed == []


@pytest.mark.parametrize("ours", [False, True], ids=["un-autre", "le-notre"])
def test_an_unknown_order_holds_only_itself(bench: Bench, ours: bool) -> None:
    ticket = bench.rest()
    due, listed = decided(bench), bench.path.broker.open_orders()
    seen = UnknownOrdersError(
        readable=() if ours else listed, unknown={ticket if ours else 9_000_001: UnknownOrder.CHANGING}
    )
    bench.broker.orders_error = seen
    assert bench.cancels.act(due) is (ExitAct.WAITS if ours else ExitAct.TRIED)
    assert len(bench.signed) == (0 if ours else 1)


def test_without_room_in_the_quota_nothing_is_signed_and_no_failure_counts(bench: Bench) -> None:
    ticket = bench.rest()
    bench.stopping, bench.room = True, False
    with capture_logs() as logs:
        bench.run(5)
    assert bench.signed == [] and bench.left() == {ticket} and len(told(logs, "no_room")) == 1
    bench.room = True
    bench.run()
    assert bench.statuses() == [S.SENT] and bench.left() == set()


def test_the_lease_is_proven_before_each_reading_and_before_signing(bench: Bench) -> None:
    bench.rest()
    bench.stopping = True
    bench.run()
    assert bench.asked == ["bail", "ordres", "bail", "signature"] and bench.statuses() == [S.SENT]
    bench.asked.clear()
    bench.run()
    assert bench.asked == ["bail", "historique"] and bench.cancels.due() == ()


@pytest.mark.parametrize(
    ("lease", "asked", "event", "act"),
    [
        ([False], ["bail"], "orders_unread", ExitAct.WAITS),
        ([True, False], ["bail", "ordres", "bail"], "not_signed", ExitAct.BLOCKED),
    ],
    ids=["avant-la-lecture", "avant-la-signature"],
)
def test_without_a_proven_lease_nothing_is_signed_and_the_next_pass_cancels(
    bench: Bench, lease: list[bool], asked: list[str], event: str, act: ExitAct
) -> None:
    ticket = bench.rest()
    bench.stopping, bench.lease = True, list(lease)
    with capture_logs() as logs:
        bench.run()
    assert bench.asked == asked and bench.acts == [act]
    assert bench.signed == [] and bench.left() == {ticket}
    [line] = told(logs, event)
    assert (line["log_level"], line["order_ticket"], line["what"]) == ("critical", ticket, "LEASE_UNPROVEN")
    bench.run()
    assert bench.left() == set() and bench.statuses() == [S.SENT]


def test_without_a_proven_lease_the_history_is_not_read_and_stays_due(bench: Bench) -> None:
    """Rien n'a été lu : la question n'attend pas dix secondes de plus, elle se repose au passage suivant."""
    ticket = bench.rest()
    bench.stopping = True
    bench.run()
    bench.lease = [False]
    with capture_logs() as logs:
        bench.run()
    assert bench.broker.histories == [] and bench.acts == [ExitAct.WAITS]
    [line] = told(logs, "history_unread")
    assert (line["log_level"], line["order_tickets"], line["what"]) == ("critical", [ticket], "LEASE_UNPROVEN")
    bench.run()
    assert len(bench.broker.histories) == 1 and bench.cancels.due() == ()


def test_a_position_is_not_the_business_of_this_part(bench: Bench) -> None:
    due = DueExit(position_ticket=7, order_ticket=None, due_since=bench.path.clock.now())
    assert bench.cancels.act(due) is ExitAct.BLOCKED


@pytest.mark.parametrize(
    "error",
    [ExitRefusedError(ExitRefusal.TARGET_GONE), SignatureError("clé absente")],
    ids=["refusee", "cle-absente"],
)
def test_a_cancellation_that_cannot_be_signed_stays_due(bench: Bench, error: Exception) -> None:
    ticket = bench.rest()
    bench.stopping, bench.signing_error = True, error
    bench.run()
    assert bench.acts == [ExitAct.BLOCKED] and bench.left() == {ticket}
    bench.signing_error = None
    bench.run()
    assert bench.left() == set()


@pytest.mark.parametrize(
    ("answer", "act"),
    [
        (WaitCause.QUOTA_BUSY, ExitAct.WAITS),
        (WaitCause.MARKET_CLOSED, ExitAct.WAITS),
        (WaitCause.BASE_DOWN, ExitAct.BLOCKED),
        (WaitCause.BROKER_DOWN, ExitAct.BLOCKED),
        (None, ExitAct.BLOCKED),
        (S.REJECTED, ExitAct.TRIED),
        (S.UNKNOWN, ExitAct.TRIED),
    ],
)
def test_the_loop_learns_whether_the_broker_answered(
    bench: Bench, answer: CommandStatus | WaitCause | None, act: ExitAct
) -> None:
    bench.rest()
    bench.held, bench.instead = True, answer
    due = decided(bench)
    assert bench.cancels.act(due) is act
    assert bench.opening.holds(due, GOLD) is (answer is WaitCause.MARKET_CLOSED)


# --- jamais deux fois -------------------------------------------------------------------------------------------------


def test_a_refused_cancellation_is_decided_again_later_and_later(bench: Bench) -> None:
    ticket = bench.rest()
    bench.stopping = True
    for _ in range(3):
        bench.path.broker.script_send(ForceRetcode(TradeRetcode.REJECT))
    bench.run()
    assert bench.statuses() == [S.REJECTED] and bench.acts == [ExitAct.TRIED]
    [due] = bench.cancels.due()
    assert bench.cancels.act(due) is ExitAct.TRIED  # au même instant : la réponse reste celle du dernier essai
    assert len(bench.signed) == 1
    bench.run(60)
    assert bench.left() == set() and bench.statuses() == [S.REJECTED, S.REJECTED, S.REJECTED, S.SENT]
    assert {one.order_ticket for one in bench.signed} == {ticket}
    waited = [(b.created_at - a.created_at) for a, b in zip(bench.signed, bench.signed[1:], strict=False)]
    assert waited == sorted(waited) and waited[0] < waited[-1]


def test_a_cancellation_without_an_answer_is_never_doubled(bench: Bench) -> None:
    ticket = bench.rest()
    bench.stopping = True
    bench.path.broker.script_send(Timeout(executed=False))
    bench.run(300)
    assert len(bench.signed) == 1 and bench.statuses() == [S.UNKNOWN]
    assert bench.left() == {ticket} and bench.acts == [ExitAct.WAITS]
    assert bench.broker.histories == []  # encore en attente : l'historique ne dirait rien


@pytest.mark.parametrize("lost", [LoseResponse(), Timeout(executed=True)], ids=["perdue", "delai"])
def test_a_lost_answer_is_proven_by_the_history(bench: Bench, lost: LoseResponse | Timeout) -> None:
    bench.rest()
    bench.stopping = True
    bench.path.broker.script_send(lost)
    with capture_logs() as logs:
        bench.run(2)
    assert bench.left() == set() and bench.statuses() == [S.SENT] and len(bench.signed) == 1
    assert len(bench.broker.histories) == 1 and len(told(logs, "cancelled")) == 1
    bench.run(3)
    assert len(bench.broker.histories) == 1


@pytest.mark.parametrize("restarted", [False, True], ids=["meme-programme", "redemarre"])
def test_an_old_order_is_found_however_the_terminal_chooses_its_period(bench: Bench, restarted: bool) -> None:
    """Posé deux jours avant son annulation, dont la réponse se perd."""
    bench.rest()
    bench.path.clock.advance(2 * 86400)
    bench.stopping, bench.broker.by_setup = True, True
    bench.path.broker.script_send(LoseResponse())
    if restarted:
        bench.broker.history_error = QuotaBusyError("quota")
        bench.run()
        bench.restart()
        bench.broker.history_error = None
    bench.run(2)
    assert bench.statuses() == [S.SENT] and len(bench.signed) == 1


def test_a_terminal_lost_during_the_history_interrupts_the_loop(bench: Bench) -> None:
    bench.rest()
    bench.stopping = True
    bench.run()
    bench.broker.history_error = BrokerDisconnectedError("terminal perdu")
    with pytest.raises(BrokerDisconnectedError):
        bench.run()
    bench.broker.history_error = None
    bench.run()  # aucune lecture n'a eu lieu : elle reste due
    assert bench.cancels.due() == ()


@pytest.mark.parametrize("error", [BrokerError("refusé"), ValueError("ligne illisible")])
def test_a_failed_history_is_said_and_not_asked_at_every_pass(bench: Bench, error: Exception) -> None:
    bench.rest()
    bench.stopping = True
    bench.path.broker.script_send(LoseResponse())
    bench.broker.history_error = error
    with capture_logs() as logs:
        bench.run(4)
    assert len(bench.broker.histories) == 1 and bench.statuses() == [S.UNKNOWN] and bench.acts == [ExitAct.WAITS]
    assert [log["what"] for log in told(logs, "history_unread")] == [type(error).__name__]
    bench.broker.history_error = None
    bench.run(10)
    assert bench.statuses() == [S.SENT] and bench.cancels.due() == ()


def test_a_question_put_off_does_not_ask_for_the_lease(bench: Bench) -> None:
    bench.rest()
    bench.stopping = True
    bench.path.broker.script_send(LoseResponse())
    bench.broker.history_error = BrokerError("refusé")
    bench.run(2)
    bench.asked.clear()
    bench.run(3)
    assert bench.asked == [] and bench.acts == [ExitAct.WAITS]


def test_an_unread_history_names_every_order_left_and_speaks_again_when_they_change(bench: Bench) -> None:
    """Sans tous les numéros, l'alerte finirait dès que le sort d'un seul serait prouvé."""
    first = bench.rest()
    bench.stopping = True
    bench.broker.history_error = BrokerError("refusé")
    bench.path.broker.script_send(LoseResponse())
    with capture_logs() as logs:
        bench.run(3)
        second = bench.rest()
        bench.path.broker.script_send(LoseResponse())
        bench.run(3)
    assert [log["order_tickets"] for log in told(logs, "history_unread")] == [[first], [first, second]]


def test_a_quota_missing_between_the_two_readings_waits_like_a_failure(bench: Bench) -> None:
    bench.rest()
    bench.stopping = True
    bench.run()
    bench.broker.deals_error = QuotaBusyError("quota")
    bench.run(5)
    assert (len(bench.broker.histories), bench.broker.deals) == (1, 1) and bench.acts == [ExitAct.WAITS]
    bench.broker.deals_error = None
    bench.run(10)
    assert bench.cancels.due() == ()


def test_an_alert_that_lasts_is_not_written_at_every_pass(bench: Bench) -> None:
    bench.rest()
    bench.stopping = True
    bench.path.broker.script_send(Timeout(executed=False))
    with capture_logs() as logs:
        bench.run(100)
    assert len(told(logs, "advice_alert")) == 1


def test_an_order_filled_meanwhile_proves_that_the_cancellation_failed(bench: Bench) -> None:
    ticket = bench.rest()
    bench.stopping = True
    bench.path.broker.script_send(Timeout(executed=False))
    bench.run()
    bench.fill(ticket)
    bench.run(20)
    assert bench.statuses() == [S.FAILED] and bench.cancels.due() == ()


def test_an_unread_history_is_asked_again_and_less_and_less_often(bench: Bench) -> None:
    bench.rest()
    bench.stopping = True
    bench.path.broker.script_send(LoseResponse())
    bench.broker.history_error = QuotaBusyError("quota")
    bench.run(4)
    assert len(bench.broker.histories) == 3 and bench.statuses() == [S.UNKNOWN]  # un quota occupé reste dû
    bench.broker.history_error, bench.broker.late = None, True
    bench.run(60)
    assert len(bench.broker.histories) == 3 + 3  # tout de suite, après 10 secondes, puis 20 ; la suivante après 40
    bench.broker.late = False
    bench.run(11)
    assert bench.statuses() == [S.SENT]


# --- exécuté pendant son annulation -----------------------------------------------------------------------------------


REFUSED = TradeRetcode.INVALID_ORDER


def filled_during_its_cancellation(bench: Bench, *, emergency: bool = False) -> int:
    """L'ordre s'exécute quand l'annulation arrive : le serveur la refuse."""
    ticket = bench.rest()
    bench.stopping, bench.emergency = not emergency, emergency
    dispatch = bench.send

    def race(command: ManagementCommand) -> CommandStatus | WaitCause | None:
        bench.path.broker.script_send(ForceRetcode(REFUSED))
        answer = dispatch(command)
        bench.fill(ticket)
        return answer

    bench.cancels._send = race
    bench.run()
    assert bench.statuses() == [S.REJECTED] and bench.left() == set()
    return ticket


@pytest.mark.parametrize("emergency", [False, True], ids=["arret-demande", "arret-d-urgence"])
def test_the_position_is_named_at_the_next_pass(bench: Bench, emergency: bool) -> None:
    ticket = filled_during_its_cancellation(bench, emergency=emergency)
    with capture_logs() as logs:
        bench.run()
    [line] = told(logs, "order_filled")
    assert (line["order_ticket"], line["position_identifiers"], line["end"]) == (ticket, [ticket], "POSITION_SEEN")
    assert line["log_level"] == "critical" and bench.cancels.due() == () and len(bench.signed) == 1


def test_a_position_not_shown_yet_keeps_the_order_due(bench: Bench) -> None:
    ticket = filled_during_its_cancellation(bench)
    bench.hidden = True
    with capture_logs() as logs:
        bench.run(40)
    assert [one.order_ticket for one in bench.cancels.due()] == [ticket] and bench.acts == [ExitAct.WAITS]
    assert len(told(logs, "fate_unproven")) == 1 and told(logs, "order_filled") == []
    bench.hidden = False
    bench.run(60)
    assert bench.cancels.due() == ()


def test_a_position_already_closed_by_its_stop_leaves_nothing(bench: Bench) -> None:
    ticket = filled_during_its_cancellation(bench)
    bench.position_over(ticket)
    with capture_logs() as logs:
        bench.run()
    [line] = told(logs, "order_filled")
    assert line["end"] == "POSITION_CLOSED" and bench.cancels.due() == ()


def test_the_program_dies_after_the_refusal_and_the_next_one_still_looks_for_it(bench: Bench) -> None:
    ticket = filled_during_its_cancellation(bench)
    bench.restart()
    with capture_logs() as logs:
        bench.run()
    assert [log["order_ticket"] for log in told(logs, "order_filled")] == [ticket]
    assert bench.cancels.due() == () and len(bench.signed) == 1


def test_an_old_order_whose_position_is_closed_raises_no_alert_at_each_start(bench: Bench) -> None:
    ticket = filled_during_its_cancellation(bench)
    bench.position_over(ticket)
    for _ in range(2):
        bench.restart()
        with capture_logs() as logs:
            bench.run()
        [line] = told(logs, "order_filled_before")
        assert line["log_level"] == "info" and told(logs, "order_filled") == [] and bench.cancels.due() == ()


def test_the_base_failing_while_the_answer_is_written_keeps_the_order_due(bench: Bench) -> None:
    bench.rest()
    bench.stopping = True
    bench.path.broker.script_send(LoseResponse())
    bench.run()
    written, bench.cancels._apply = bench.cancels._apply, unwritten
    with pytest.raises(CommandJournalError):
        bench.run()
    assert bench.statuses() == [S.UNKNOWN] and len(bench.cancels.due()) == 1
    bench.cancels._apply = written
    bench.run(11)
    assert bench.statuses() == [S.SENT] and bench.cancels.due() == ()


# --- après un redémarrage ---------------------------------------------------------------------------------------------


def test_a_restart_finishes_a_cancellation_already_signed(bench: Bench) -> None:
    """Refusée, puis le programme meurt. Personne ne redemande l'arrêt : l'ordre est encore à annuler."""
    ours = bench.rest()
    bench.stopping = True
    bench.path.broker.script_send(ForceRetcode(TradeRetcode.REJECT))
    bench.run()
    bench.restart()
    later = bench.rest()
    bench.run(30)
    assert bench.left() == {later} and bench.statuses() == [S.REJECTED, S.SENT]
    assert {one.order_ticket for one in bench.signed} == {ours}


def test_a_restart_never_doubles_a_cancellation_without_an_answer(bench: Bench) -> None:
    bench.rest()
    bench.stopping = True
    bench.path.broker.script_send(LoseResponse())
    bench.broker.history_error = QuotaBusyError("quota")
    bench.run(2)
    assert bench.statuses() == [S.UNKNOWN]
    bench.restart()
    bench.broker.history_error = None
    bench.run()
    assert bench.statuses() == [S.SENT] and len(bench.signed) == 1


def unwritten(*_: object) -> CommandStatus:
    raise CommandJournalError("base illisible")


def test_an_unreadable_base_signs_nothing(bench: Bench) -> None:
    bench.rest()
    due = decided(bench)

    def unread(_command_id: UUID) -> None:
        raise CommandJournalError("base illisible")

    bench.signed.append(bench.path.cancelling(bench.path.broker.open_orders()[0]))
    bench.cancels._read = unread
    with pytest.raises(CommandJournalError):
        bench.cancels.act(due)
    assert len(bench.signed) == 1
