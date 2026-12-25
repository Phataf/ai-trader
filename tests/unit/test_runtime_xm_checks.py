"""Les contrôles d'entrée d'un compte XM (``runtime.xm_checks``) : un seul objet, lu avant l'intention et avant l'envoi.

Vrais : la passerelle et le répartiteur. Fictifs : chaque contrôle, le journal et le courtier.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from tests.dispatch_support import World, closing, entry
from tests.gateway_support import MemoryJournal, RefusedError
from tests.modification_support import no_previous_modification
from traderia.control_service.xm_loop import BaseLostError
from traderia.core.contracts.enums import CommandStatus
from traderia.mt5.dispatch import Command, Dispatcher
from traderia.mt5.gateway import AccountGateway
from traderia.runtime.xm_checks import EntryCheck, EntryChecks
from traderia.runtime.xm_failures import XmFailures
from traderia.storage.db.command_journal import CommandJournalError

pytestmark = pytest.mark.unit

A = "xm-demo-a"
S = CommandStatus


class Checks:
    def __init__(self) -> None:
        self.reasons: dict[EntryCheck, tuple[str, ...]] = {}
        self.errors: dict[EntryCheck, Exception] = {}
        self.read: list[EntryCheck] = []
        self.each = {check: self.checking(check) for check in EntryCheck}
        self.failures = XmFailures(account_ref=A, lease_taken=lambda: False)
        self.together = EntryChecks(self.each, account_ref=A, failures=self.failures)

    def checking(self, check: EntryCheck) -> Callable[[], tuple[str, ...]]:
        def checked() -> tuple[str, ...]:
            self.read.append(check)
            if check in self.errors:
                raise self.errors[check]
            return self.reasons.get(check, ())

        return checked


@pytest.fixture
def checks() -> Checks:
    return Checks()


@pytest.mark.parametrize("missing", EntryCheck)
def test_no_service_without_every_check(checks: Checks, missing: EntryCheck) -> None:
    del checks.each[missing]
    with pytest.raises(ValueError, match=missing.value):
        EntryChecks(checks.each, account_ref=A, failures=checks.failures)


def test_all_agree_and_each_was_read_once(checks: Checks) -> None:
    assert checks.together(A) == ()
    assert checks.read == list(EntryCheck)


@pytest.mark.parametrize("check", EntryCheck)
def test_each_check_refuses_by_itself(checks: Checks, check: EntryCheck) -> None:
    checks.reasons[check] = ("un", "deux")
    assert checks.together(A) == (f"{check.value}:un", f"{check.value}:deux")


@pytest.mark.parametrize("check", EntryCheck)
def test_an_unreadable_check_refuses_and_the_others_are_read(checks: Checks, check: EntryCheck) -> None:
    checks.errors[check] = CommandJournalError("lente")
    assert checks.together(A) == (f"{check.value}:UNREAD",)
    assert checks.read == list(EntryCheck)


def test_a_defect_is_never_hidden(checks: Checks) -> None:
    checks.errors[EntryCheck.MARKET] = KeyError("défaut")
    with pytest.raises(KeyError):
        checks.together(A)


def test_another_account_is_refused_without_a_reading(checks: Checks) -> None:
    assert checks.together("xm-demo-b") != ()
    assert checks.read == []


# --- juste avant l'envoi ----------------------------------------------------------------------------------------------


class Sending:
    def __init__(self, checks: Checks, command: Command) -> None:
        self.command, self.world = command, World(command)
        journal = MemoryJournal(command)
        self.world.states = journal.states
        gateway = AccountGateway(
            journal,
            account_ref=A,
            reread=lambda: None,
            book_open=lambda _ref: True,
            entry_gate=checks.together,
            nothing_written=lambda error: isinstance(error, RefusedError),
            clock=self.world.clock,
        )
        assert gateway.rebuild()
        self.dispatcher = Dispatcher(
            journal=gateway,
            verify=lambda _command: (),
            prepare=self.world.prepare,
            entry_doubts=gateway.entry_doubts,
            stop_move_unknown=lambda _ticket: False,
            stop_state=self.world.stop_state,
            clock=self.world.clock,
            modifications=no_previous_modification(),
        )

    def go(self) -> CommandStatus:
        return self.dispatcher.dispatch(self.command)


@pytest.mark.parametrize("check", EntryCheck)
def test_a_check_that_changed_since_the_judgement_stops_the_entry(checks: Checks, check: EntryCheck) -> None:
    sending = Sending(checks, entry())
    assert checks.together(A) == ()
    checks.reasons[check] = ("a changé",)
    assert sending.go() is S.CANCELLED
    assert sending.world.sends == 0


def test_a_check_that_changes_during_the_preparation_stops_the_entry(checks: Checks) -> None:
    """Relu une dernière fois après « j'envoie », avant l'appel."""
    sending = Sending(checks, entry())
    sending.world.on_prepare = lambda: checks.reasons.update({EntryCheck.GATE: ("arrêt posé",)})
    assert sending.go() is S.REJECTED
    assert sending.world.sends == 0


def test_a_lost_base_during_the_send_is_a_refusal_before_any_call(checks: Checks) -> None:
    checks.errors[EntryCheck.REGISTER] = BaseLostError("liaison")
    sending = Sending(checks, entry())
    assert sending.go() is S.CANCELLED
    assert sending.world.sends == 0


def test_a_close_reads_none_of_them(checks: Checks) -> None:
    checks.reasons = dict.fromkeys(EntryCheck, ("fermé",))
    sending = Sending(checks, closing())
    assert sending.go() in {S.FILLED, S.SENT, S.UNKNOWN}
    assert checks.read == [] and sending.world.sends == 1
