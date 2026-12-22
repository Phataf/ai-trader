"""Pannes du journal durable vues par la passerelle (jalon 1.7.3) : après une écriture en échec ou incertaine, rien ne
part avant une reconstruction, et rien n'est jamais renvoyé.

Le journal réel (``PgCommandJournal``) écrit sur un double de base, avec une liaison perdue avant ou après l'écriture,
ou un bail perdu. Le répartiteur et la passerelle sont réels. Le courtier compte les envois.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from tests.command_journal_support import Fault, JournalBase, journal
from tests.dispatch_support import Answer, Command, cancelling, closing, entry, moving_stop, partial_closing
from tests.factories import NOW
from tests.gateway_support import Desk
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import FixedClock
from traderia.mt5.gateway import GatewayClosedError
from traderia.storage.db.command_journal import CommandJournalError, nothing_was_written

pytestmark = pytest.mark.fault

S = CommandStatus
COMMANDS = [entry, closing, partial_closing, moving_stop, cancelling]
UNCONFIRMED = [[fault] * 3 for fault in (Fault.LOST_BEFORE, Fault.LOST_AFTER)]
LEASE = [[Fault.LEASE_STALE], [Fault.LEASE_NOT_HELD], [Fault.LOST_AFTER, Fault.LEASE_STALE]]
CUTS = [*UNCONFIRMED, *LEASE]


def life(base: JournalBase, *commands: Command, former: Desk | None = None) -> Desk:
    """Une vie du processus sur la même base et le même courtier que la précédente."""
    base.commands.update({command.command_id: command for command in commands})
    clock = FixedClock(NOW)
    return Desk(
        journal(base, clock=clock),
        base.states,
        commands,
        clock=clock,
        worlds=former.worlds if former else None,
        nothing_written=nothing_was_written,
    )


def base_of(*commands: Command) -> JournalBase:
    return JournalBase({command.command_id: S.PENDING for command in commands}, clock=FixedClock(NOW))


@pytest.mark.parametrize("make", COMMANDS)
@pytest.mark.parametrize("cut", CUTS, ids=lambda cut: "+".join(fault.name for fault in cut))
@pytest.mark.parametrize("written", [0, 1], ids=["au-depart", "a-l-issue"])
def test_no_cut_ever_sends_twice_nor_loses_an_exit(make: Callable[[], Command], cut: list[Fault], written: int) -> None:
    command, exit_ = make(), closing()
    base = base_of(command, exit_)
    desk = life(base, command, exit_)
    desk.answer(command, Answer.DONE)
    assert desk.gateway.rebuild()
    base.faults = [*[Fault.NONE] * written, *cut]
    with pytest.raises(CommandJournalError):
        desk.dispatcher.dispatch(command)
    assert desk.sends(command) == written
    with pytest.raises(GatewayClosedError):
        desk.dispatcher.dispatch(exit_)
    assert desk.sends(exit_) == 0

    assert desk.gateway.rebuild()  # la base répond de nouveau
    assert base.states[command.command_id] is not S.SENDING
    desk.dispatcher.dispatch(exit_)
    assert (desk.sends(exit_), desk.sends(command)) == (1, written)


@pytest.mark.parametrize("make", COMMANDS)
def test_a_long_cut_keeps_everything_closed_until_the_base_answers(make: Callable[[], Command]) -> None:
    command, exit_ = make(), closing()
    base = base_of(command, exit_)
    desk = life(base, command, exit_)
    assert desk.gateway.rebuild()
    base.faults = [Fault.NONE, *[Fault.LOST_BEFORE] * 9]  # parti, puis rien ne s'écrit : l'issue et deux essais
    with pytest.raises(CommandJournalError):
        desk.dispatcher.dispatch(command)
    for _ in range(2):
        assert not desk.gateway.rebuild()
        with pytest.raises(GatewayClosedError):
            desk.dispatcher.dispatch(exit_)
    assert desk.gateway.rebuild()
    assert (base.states[command.command_id], desk.sends(command)) == (S.UNKNOWN, 1)
    assert not desk.gateway.entries_open
    desk.dispatcher.dispatch(exit_)
    assert desk.sends(exit_) == 1


@pytest.mark.parametrize("make", COMMANDS)
def test_a_rebuild_without_the_lease_keeps_everything_closed(make: Callable[[], Command]) -> None:
    """Un bail perdu touche tout le compte : aucune commande n'est mise de côté pour cela."""
    command, exit_ = make(), closing()
    base = base_of(command, exit_)
    base.states[command.command_id] = S.SENDING
    desk = life(base, command, exit_)
    base.faults = [Fault.LEASE_NOT_HELD]
    assert not desk.gateway.rebuild()
    with pytest.raises(GatewayClosedError):
        desk.dispatcher.dispatch(exit_)
    assert (desk.sends(command), desk.sends(exit_)) == (0, 0)


@pytest.mark.parametrize("make", COMMANDS)
def test_a_restarted_process_starts_closed_and_finds_the_unknown_outcome(make: Callable[[], Command]) -> None:
    command, exit_, order = make(), closing(), entry()
    base = base_of(command, exit_, order)
    base.states[command.command_id] = S.SENDING  # le processus précédent est mort pendant l'envoi
    desk = life(base, command, exit_, order)
    with pytest.raises(GatewayClosedError):
        desk.dispatcher.dispatch(exit_)
    assert desk.gateway.rebuild()
    assert base.states[command.command_id] is S.UNKNOWN
    assert desk.dispatcher.dispatch(order) is S.CANCELLED
    desk.dispatcher.dispatch(exit_)
    assert (desk.sends(command), desk.sends(exit_), desk.sends(order)) == (0, 1, 0)
