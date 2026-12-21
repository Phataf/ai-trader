"""Balayage des commandes échues (jalon 1.7.3) : à chaque passage du connecteur, une commande jamais remise dont
l'échéance est passée devient ``EXPIRED``, état définitif.

Une fermeture n'est remplacée qu'une fois ``EXPIRED`` écrit : le balayage ne doit donc rien laisser derrière lui, ni
s'arrêter à la première commande qui résiste, ni se taire quand une sortie attend trop longtemps.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from structlog.testing import capture_logs

from tests.command_journal_support import SETTINGS, A, Command, Fault, JournalBase, journal, refused
from tests.dispatch_support import closing, entry, moving_stop
from tests.factories import NOW
from traderia.core.contracts.enums import CommandStatus
from traderia.storage.db.command_journal import CommandJournalError, MoveRefusal

S = CommandStatus
EXPIRY = NOW + timedelta(seconds=30)
PERIOD = timedelta(seconds=SETTINGS.expiry_sweep_period_seconds)


def based(*commands: Command) -> JournalBase:
    base = JournalBase({command.command_id: S.PENDING for command in commands})
    base.commands = {command.command_id: command for command in commands}
    return base


def test_an_overdue_command_of_either_kind_is_expired_at_the_instant_of_the_sweep() -> None:
    order, close = entry(), closing()
    base = based(order, close)
    assert set(journal(base).expire_overdue(A, EXPIRY)) == {order.command_id, close.command_id}
    assert set(base.states.values()) == {S.EXPIRED}
    assert {call["noted_at"] for call in base.calls} == {EXPIRY}
    assert {call["reason"] for call in base.calls} == {"échéance dépassée, jamais remise"}


def test_the_exits_go_first() -> None:
    order, close = entry(), closing()
    base = based(order, close)
    journal(base).expire_overdue(A, EXPIRY)
    assert [call["command_id"] for call in base.calls] == [close.command_id, order.command_id]


def test_a_command_not_due_yet_stays() -> None:
    close = closing()
    base = based(close)
    assert journal(base).expire_overdue(A, EXPIRY - timedelta(microseconds=1)) == ()
    assert base.calls == []


@pytest.mark.parametrize("status", [s for s in S if s is not S.PENDING])
def test_only_a_pending_command_is_expired(status: CommandStatus) -> None:
    close = closing()
    base = based(close)
    base.states[close.command_id] = status
    assert journal(base).expire_overdue(A, EXPIRY + timedelta(hours=1)) == ()
    assert base.states[close.command_id] is status


def test_a_command_taken_meanwhile_is_passed_over_and_the_others_go_on() -> None:
    base = based(moving_stop(), closing())
    base.faults = [refused(MoveRefusal.STATE_CHANGED)]
    with capture_logs() as logs:
        done = journal(base).expire_overdue(A, EXPIRY)
    taken, other = (call["command_id"] for call in base.calls)  # rien n'ordonne deux sorties de même échéance
    assert done == (other,)
    assert (base.states[taken], base.states[other]) == (S.PENDING, S.EXPIRED)
    assert [log["log_level"] for log in logs if log["event"] == "command_journal.expiry_overtaken"] == ["info"]


def test_a_refused_expiry_does_not_stop_the_others_and_is_critical_for_an_exit() -> None:
    base = based(closing(), closing())
    base.faults = [refused(MoveRefusal.NOT_YET_EXPIRED)]
    with capture_logs() as logs:
        done = journal(base).expire_overdue(A, EXPIRY)
    stuck, other = (call["command_id"] for call in base.calls)
    assert done == (other,)
    (entry_,) = [log for log in logs if log["event"] == "command_journal.expiry_refused"]
    assert (entry_["log_level"], entry_["command_id"]) == ("critical", str(stuck))


def test_a_damaged_sequence_is_told_and_does_not_hold_the_other_exits() -> None:
    broken, close = closing(), closing()
    base = based(broken, close)
    base.damaged = {broken.command_id}
    with capture_logs() as logs:
        done = journal(base).expire_overdue(A, EXPIRY)
    assert done == (close.command_id,)
    assert base.states[broken.command_id] is S.PENDING
    (entry_,) = [log for log in logs if log["event"] == "command_journal.integrity_broken"]
    assert (entry_["log_level"], entry_["account_ref"]) == ("critical", A)
    assert entry_["command_ids"] == [str(broken.command_id)]


def test_a_lease_that_is_lost_ends_the_sweep() -> None:
    """Le bail vaut pour toutes les commandes : inutile d'essayer les suivantes."""
    base = based(closing(), closing())
    base.faults = [refused(MoveRefusal.LEASE_NOT_HELD)]
    with pytest.raises(CommandJournalError):
        journal(base).expire_overdue(A, EXPIRY)
    assert len(base.calls) == 1


def test_a_lost_connection_ends_the_sweep_with_an_error() -> None:
    """La base ne répond plus : insister sur chaque commande ferait attendre le passage. Le suivant reprendra."""
    base = based(closing(), closing())
    base.faults = [Fault.LOST_BEFORE] * 3
    with pytest.raises(CommandJournalError):
        journal(base).expire_overdue(A, EXPIRY)
    assert len(base.calls) == 3
    base.faults = []
    assert len(journal(base).expire_overdue(A, EXPIRY + PERIOD)) == 2


@pytest.mark.parametrize(("late", "alerts"), [(PERIOD, 0), (PERIOD + timedelta(microseconds=1), 1)])
def test_an_exit_left_pending_beyond_one_sweep_period_is_critical(late: timedelta, alerts: int) -> None:
    close, order = closing(), entry()
    base = based(close, order)
    with capture_logs() as logs:
        journal(base).expire_overdue(A, EXPIRY + late)
    found = [log for log in logs if log["event"] == "command_journal.exit_expiry_late"]
    assert len(found) == alerts
    assert all(log["log_level"] == "critical" for log in found)
    assert all(log["command_id"] == str(close.command_id) for log in found)  # une entrée échue n'est pas une sortie
    assert set(base.states.values()) == {S.EXPIRED}  # signalée, et expirée quand même


@pytest.mark.parametrize("account", ["xm-demo-b", ""])
def test_another_account_than_the_one_of_the_lease_is_refused(account: str) -> None:
    with pytest.raises(ValueError, match="compte"):
        journal(based(closing())).expire_overdue(account, EXPIRY)


def test_an_instant_without_time_zone_is_refused() -> None:
    with pytest.raises(ValueError, match="fuseau"):
        journal(based(closing())).expire_overdue(A, NOW.replace(tzinfo=None))
