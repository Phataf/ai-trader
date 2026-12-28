"""L'envoi d'une commande signée sur un compte XM (``runtime.xm_sending``), et la réponse qu'en reçoit la boucle.

Vrais : le répartiteur, l'expéditeur des sorties et les sorties (``xm_exits``). Fictifs : le courtier, le journal, la
signature.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.dispatch_support import Answer, World, closing, entry
from tests.modification_support import no_previous_modification
from tests.unit.test_exit_alerts import Noted
from tests.unit.test_runtime_exit_sending import DUE_SINCE, HELD, A
from tests.unit.test_runtime_exit_sending import Bench as SenderBench
from tests.unit.test_runtime_xm_exits import Bench as ExitBench
from tests.unit.test_runtime_xm_failures import CUT, STATEMENT_CUT, caused
from traderia.control.exits import CommandReading
from traderia.control_service.exit_alerts import ExitAlerts, WaitCause
from traderia.control_service.loop import DueExit
from traderia.control_service.xm_loop import ExitAct, ServiceHaltError
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import BrokerError, BrokerTradeResult, TradeRetcode
from traderia.mt5.dispatch import Call, Command, Dispatcher
from traderia.mt5.gateway import GatewayThreadError
from traderia.mt5.prepare import PreparationRefusedError
from traderia.mt5.quota_patience import QuotaBusyError
from traderia.runtime.exit_sending import SignedExitSender
from traderia.runtime.xm_failures import XmFailures
from traderia.runtime.xm_sending import BrokerAnswers, XmSend
from traderia.storage.db.budget import SharedBudgetUnavailableError
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

S = CommandStatus
SHARED_QUOTA_SLOW = caused(SharedBudgetUnavailableError("quota"), STATEMENT_CUT)
SHARED_QUOTA_LOST = caused(SharedBudgetUnavailableError("quota"), CUT)


class Sending:
    """Le répartiteur sur un monde fictif, entouré comme dans le service."""

    def __init__(self, command: Command, answer: Answer = Answer.DONE) -> None:
        self.command = command
        self.world = World(command, answer)
        self.before: list[int] = []  # envois déjà faits quand ``sending`` est appelée
        self.unverifiable = False
        answers = BrokerAnswers(self.world.prepare)
        dispatcher = Dispatcher(
            journal=self.world,
            verify=self.verify,
            prepare=answers.prepare,
            entry_doubts=self.world.entry_doubts,
            stop_move_unknown=self.world.stop_move_unknown,
            stop_state=self.world.stop_state,
            clock=self.world.clock,
            modifications=no_previous_modification(),
        )
        self.send = XmSend(
            dispatcher.dispatch,
            account_ref=A,
            held_here=answers.held_here,
            sending=lambda: self.before.append(self.world.sends),
            failures=XmFailures(account_ref=A, lease_taken=lambda: False),
        )

    def verify(self, command: Command) -> tuple[str, ...]:
        if self.unverifiable:
            raise BrokerError("compte illisible")
        return self.world.verify(command)

    def close(self) -> CommandStatus | WaitCause | None:
        assert isinstance(self.command, ManagementCommand)
        return self.send.close(self.command)


# --- qui a refusé : nous, ou le courtier ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("answer", "status"),
    [(Answer.DONE, S.FILLED), (Answer.LOST_EXECUTED, S.UNKNOWN), (Answer.REFUSED, S.REJECTED)],
)
def test_what_the_broker_answered_is_told_as_it_is(answer: Answer, status: CommandStatus) -> None:
    sending = Sending(closing(), answer)
    assert sending.close() is status
    assert sending.before == [0] and sending.world.sends == 1


@pytest.mark.parametrize(
    ("code", "answer"), [(TradeRetcode.MARKET_CLOSED, WaitCause.MARKET_CLOSED), (TradeRetcode.REJECT, S.REJECTED)]
)
def test_a_closed_market_is_the_only_refusal_with_a_name(
    monkeypatch: pytest.MonkeyPatch, code: TradeRetcode, answer: CommandStatus | WaitCause
) -> None:
    sending = Sending(closing(), Answer.REFUSED)
    monkeypatch.setattr(sending.world, "_result", lambda: BrokerTradeResult(retcode=int(code)))
    with capture_logs() as logs:
        assert sending.close() is answer
    assert sending.world.current is S.REJECTED and sending.world.sends == 1
    named = [(log["event"], log["log_level"]) for log in logs if log["event"].startswith("xm_sending.")]
    assert named == ([("xm_sending.market_closed", "warning")] if answer is WaitCause.MARKET_CLOSED else [])


def test_a_link_lost_at_the_call_is_no_answer_of_the_broker() -> None:
    sending = Sending(closing(), Answer.DISCONNECTED)
    assert sending.close() is WaitCause.BROKER_DOWN
    assert sending.world.current is S.REJECTED and sending.world.sends == 0


def test_a_close_expired_while_its_departure_was_written_was_not_tried() -> None:
    """Une base trop lente à chaque essai : « j'envoie » s'écrit, et rien n'est demandé au courtier."""
    sending = Sending(closing())
    world = sending.world

    def slow(after: CommandStatus) -> None:
        if after is S.SENDING:
            world.clock.advance(24 * 3600)

    world.on_move = slow
    assert sending.close() is WaitCause.OTHER
    assert world.moves == [(S.PENDING, S.SENDING), (S.SENDING, S.REJECTED)] and world.sends == 0


@pytest.mark.parametrize("case", ["signature", "verification", "echeance"])
def test_a_close_refused_before_the_call_is_our_failure(case: str) -> None:
    sending = Sending(closing())
    if case == "signature":
        sending.world.refusals = ("signature refusée",)
    elif case == "verification":
        sending.unverifiable = True
    else:
        sending.world.clock.advance(24 * 3600)
    with capture_logs() as logs:
        assert sending.close() is WaitCause.OTHER
    assert sending.world.sends == 0
    [line] = [log for log in logs if log["event"] == "xm_sending.held_here"]
    assert line["command_id"] == str(sending.command.command_id)


@pytest.mark.parametrize(
    ("error", "cause"),
    [
        (PreparationRefusedError("PRICE_MISSING", "aucun prix"), WaitCause.NO_PRICE),
        (PreparationRefusedError("PRICE_UNPROVEN", "prix immobile"), WaitCause.NO_PRICE),
        (QuotaBusyError("prix"), WaitCause.QUOTA_BUSY),
        (PreparationRefusedError("SPEC_MISSING", "caractéristiques"), WaitCause.OTHER),
        (PreparationRefusedError("PRICE_FOREIGN", "autre compte"), WaitCause.OTHER),
        (BrokerError("lecture"), WaitCause.BROKER_DOWN),
        (SHARED_QUOTA_SLOW, WaitCause.BASE_SLOW),
        (KeyError("défaut"), WaitCause.OTHER),
    ],
    ids=[
        "sans-prix",
        "prix-immobile",
        "quota",
        "sans-specification",
        "prix-d-ailleurs",
        "lecture",
        "quota-en-base",
        "defaut",
    ],
)
def test_why_a_close_could_not_be_prepared(error: Exception, cause: WaitCause) -> None:
    sending = Sending(closing())

    def failing() -> None:
        raise error

    sending.world.on_prepare = failing
    assert sending.close() is cause
    assert sending.world.sends == 0


def test_the_cause_of_a_command_is_never_that_of_another() -> None:
    first, second = closing(), closing()

    def prepare(command: Command) -> Call:
        if command == first:
            raise QuotaBusyError("prix")
        raise KeyError("défaut")

    answers = BrokerAnswers(prepare)
    for command, error in ((first, QuotaBusyError), (second, KeyError)):
        with pytest.raises(error):
            answers.prepare(command)
    assert answers.held_here(second.command_id) is WaitCause.OTHER
    assert answers.held_here(first.command_id) is WaitCause.QUOTA_BUSY


def test_an_entry_refused_here_keeps_its_state() -> None:
    """Un doute l'arrête : c'est voulu, et ce n'est la panne de personne."""
    sending = Sending(entry())
    sending.world.doubts = ("gardien muet",)
    assert sending.send(sending.command) is S.CANCELLED


# --- le journal ou la passerelle manque -------------------------------------------------------------------------------


class Broken:
    def __init__(self, error: Exception) -> None:
        self.calls: list[str] = []
        self.send = XmSend(
            self.dispatch,
            account_ref=A,
            held_here=self.held_here,
            sending=lambda: self.calls.append("sending"),
            failures=XmFailures(account_ref=A, lease_taken=lambda: False),
        )
        self.error = error

    def dispatch(self, _command: Command) -> CommandStatus:
        self.calls.append("dispatch")
        raise self.error

    @staticmethod
    def held_here(_command_id: UUID) -> WaitCause | None:
        raise AssertionError("rien ne dit que la commande n'est pas partie")


def test_a_journal_missed_during_the_send_is_said_and_sends_nothing_again() -> None:
    broken, command = Broken(CommandJournalError("lente")), closing()
    with capture_logs() as logs:
        assert broken.send.close(command) is None
    assert broken.calls == ["sending", "dispatch"]
    assert [log["command_id"] for log in logs] == [str(command.command_id)]


def test_a_command_cut_by_an_interruption_is_named_before_it_goes_up() -> None:
    broken, command = Broken(GatewayThreadError("fil")), closing()
    with capture_logs() as logs, pytest.raises(ServiceHaltError):
        broken.send.close(command)
    assert [log["command_id"] for log in logs] == [str(command.command_id)]


# --- jusqu'à la boucle : la réponse de l'expéditeur, puis celle des sorties -------------------------------------------


class Attempts:
    """L'expéditeur des sorties ; son envoi rend ce que l'essai lui donne."""

    def __init__(self, bench: SenderBench, sent: CommandStatus | WaitCause | None = S.FILLED) -> None:
        self.bench, self.sent, self.sends = bench, sent, 0
        self.alerts = Noted(bench.clock)
        self.sender = SignedExitSender(
            account_ref=A,
            recovery=bench.recovery,
            broker=bench.broker,
            spec=bench.spec,
            issuer=bench.issuer,
            send=self.send,
            read=bench.read,
            clock=bench.clock,
            alerts=self.alerts,
        )

    def send(self, _command: ManagementCommand) -> object:
        self.sends += 1
        return self.sent

    def attempt(self) -> tuple[bool, WaitCause | None]:
        return self.sender.attempt(DueExit(position_ticket=HELD, order_ticket=None, due_since=DUE_SINCE))


@pytest.mark.parametrize("cause", [WaitCause.OTHER, WaitCause.NO_PRICE, WaitCause.QUOTA_BUSY])
def test_a_close_held_here_is_not_a_step_done(cause: WaitCause) -> None:
    attempts = Attempts(SenderBench(), cause)
    assert attempts.attempt() == (False, cause)
    assert attempts.alerts.causes == [cause] and attempts.bench.still_due()


@pytest.mark.parametrize(
    ("error", "cause"),
    [
        (QuotaBusyError("positions"), WaitCause.QUOTA_BUSY),
        (SHARED_QUOTA_SLOW, WaitCause.BASE_SLOW),
        (SHARED_QUOTA_LOST, WaitCause.BASE_DOWN),
        (BrokerError("lecture"), WaitCause.BROKER_DOWN),
    ],
    ids=["quota", "quota-en-base-lente", "quota-en-base-perdue", "courtier"],
)
def test_why_the_position_to_close_was_not_read(error: BrokerError, cause: WaitCause) -> None:
    """Une base trop lente pour le quota partagé compte dans la durée au bout de laquelle le compte se ferme."""
    attempts = Attempts(SenderBench())
    attempts.bench.broker.positions_error = error
    assert attempts.attempt() == (False, cause)
    assert attempts.sends == 0


@pytest.mark.parametrize("last", [S.REJECTED, S.EXPIRED, S.CANCELLED, S.FAILED, S.PENDING])
def test_between_two_tries_nothing_waits_for_an_answer(last: CommandStatus) -> None:
    bench = SenderBench(last=last)
    if last is not S.PENDING:  # le refus vient de tomber : l'essai suivant attend une seconde
        for command_id in bench.readings:
            bench.readings[command_id] = CommandReading(status=last, at=bench.clock.now(), reason="refusée")
        bench.clock.advance(-1)  # la lecture du banc avance d'une seconde
    attempts = Attempts(bench)
    assert attempts.attempt() == (True, WaitCause.NEXT_TRY)
    assert attempts.sends == 0


@pytest.mark.parametrize("last", [S.SENDING, S.SENT, S.UNKNOWN])
def test_a_close_that_may_have_left_still_waits_for_its_answer(last: CommandStatus) -> None:
    attempts = Attempts(SenderBench(last=last))
    assert attempts.attempt() == (True, WaitCause.PREVIOUS_UNSETTLED)
    assert attempts.sends == 0


def test_the_alert_keeps_the_cause_of_the_last_try() -> None:
    bench, key = SenderBench(), (HELD, DUE_SINCE)
    alerts = ExitAlerts(A, unconfirmed=tuple, clock=bench.clock, monotonic=lambda: 0.0)
    alerts.look([key])
    alerts.held_back(key, WaitCause.NEXT_TRY)  # après un redémarrage, rien d'autre n'est connu
    assert alerts.why_waiting == {key: WaitCause.NEXT_TRY}
    alerts.held_back(key, WaitCause.BASE_DOWN)
    alerts.held_back(key, WaitCause.NEXT_TRY)
    assert alerts.why_waiting == {key: WaitCause.BASE_DOWN}
    alerts.left(key)
    alerts.held_back(key, WaitCause.NEXT_TRY)  # partie, puis refusée : plus aucune réponse n'est attendue
    assert alerts.why_waiting == {key: WaitCause.NEXT_TRY}


@pytest.mark.parametrize(
    ("trouble", "act"),
    [
        ("signature", ExitAct.BLOCKED),
        ("liaison", ExitAct.BLOCKED),
        ("courtier", ExitAct.TRIED),
        ("prix", ExitAct.WAITS),
    ],
)
def test_what_the_loop_learns_of_a_refused_close(trouble: str, act: ExitAct) -> None:
    sending = Sending(closing(), Answer.DISCONNECTED if trouble == "liaison" else Answer.REFUSED)
    if trouble == "signature":
        sending.world.refusals = ("signature refusée",)
    elif trouble == "prix":

        def missing() -> None:
            raise PreparationRefusedError("PRICE_MISSING", "aucun prix")

        sending.world.on_prepare = missing
    exits = ExitBench()
    due = exits.owe()
    exits.answer = Attempts(SenderBench(), sending.close()).attempt()
    assert exits.exits.act(due) is act
