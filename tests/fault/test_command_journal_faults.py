"""Pannes d'écriture du journal durable des commandes (jalon 1.7.3) : une nouvelle tentative d'écriture n'est jamais un
nouvel envoi au courtier, et une issue incertaine reste ``UNKNOWN`` jusqu'à sa réconciliation.

Le répartiteur réel (``mt5/dispatch.py``) écrit ici par ``PgCommandJournal`` sur un double de base, avec une liaison
perdue avant ou après l'écriture, à chaque écriture. Le courtier compte les envois.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from tests.command_journal_support import Fault, JournalBase, journal
from tests.dispatch_support import Answer, Command, World, cancelling, closing, entry, moving_stop, partial_closing
from tests.modification_support import no_previous_modification
from traderia.core.contracts.enums import CommandStatus
from traderia.mt5.dispatch import Dispatcher, TransitionError
from traderia.storage.db.command_journal import CommandJournalError

S = CommandStatus
COMMANDS = [entry, closing, partial_closing, moving_stop, cancelling]
LOST = [Fault.LOST_BEFORE, Fault.LOST_AFTER]


def desk(world: World, *faults: Fault) -> tuple[Dispatcher, JournalBase]:
    """Le répartiteur d'un processus : le journal vit en base (``world.states``), rien ne passe par sa mémoire."""
    base = JournalBase(world.states, faults, clock=world.clock)
    base.commands[world.command.command_id] = world.command
    worker = Dispatcher(
        journal=journal(base, clock=world.clock),
        verify=world.verify,
        prepare=world.prepare,
        entry_doubts=world.entry_doubts,
        stop_move_unknown=world.stop_move_unknown,
        stop_state=world.stop_state,
        clock=world.clock,
        modifications=no_previous_modification(),
    )
    return worker, base


@pytest.mark.parametrize("make", COMMANDS)
@pytest.mark.parametrize("fault", LOST)
@pytest.mark.parametrize("before_ok", [0, 1])
@pytest.mark.parametrize("times", [1, 2])
def test_a_write_tried_again_never_sends_again(
    make: Callable[[], Command], fault: Fault, before_ok: int, times: int
) -> None:
    """Liaison perdue une ou deux fois, sur ``SENDING`` puis sur l'issue : l'ordre part une fois, une seule."""
    world = World(make())
    worker, base = desk(world, *[Fault.NONE] * before_ok, *[fault] * times)
    worker.dispatch(world.command)
    assert world.sends == 1
    assert len(base.calls) == 2 + times  # la base est rappelée, jamais le courtier
    assert len(base.moves) == 2


@pytest.mark.parametrize("make", COMMANDS)
@pytest.mark.parametrize("fault", LOST)
def test_a_sending_never_confirmed_sends_nothing(make: Callable[[], Command], fault: Fault) -> None:
    world = World(make())
    worker, _ = desk(world, fault, fault, fault)
    with pytest.raises(CommandJournalError):
        worker.dispatch(world.command)
    assert world.sends == 0


@pytest.mark.parametrize("make", COMMANDS)
@pytest.mark.parametrize("fault", [Fault.LEASE_STALE, Fault.LEASE_NOT_HELD])
def test_a_lease_lost_at_the_send_point_sends_nothing(make: Callable[[], Command], fault: Fault) -> None:
    for faults in ([fault], [Fault.LOST_AFTER, fault]):  # au premier appel, ou au rappel après une coupure
        world = World(make())
        worker, _ = desk(world, *faults)
        with pytest.raises(CommandJournalError):
            worker.dispatch(world.command)
        assert world.sends == 0


@pytest.mark.parametrize("make", COMMANDS)
@pytest.mark.parametrize("answer", [Answer.DONE, Answer.LOST_EXECUTED, Answer.TIMEOUT_EXECUTED])
def test_an_interruption_leaves_unknown_and_never_sends_again(make: Callable[[], Command], answer: Answer) -> None:
    """L'ordre est parti, son issue n'a pas pu s'écrire, le processus s'arrête. Au redémarrage : ``UNKNOWN``, puis la
    réconciliation. Aucun chemin ne la renvoie."""
    world = World(make(), answer)
    worker, _ = desk(world, Fault.NONE, *[Fault.LOST_BEFORE] * 3)
    with pytest.raises(CommandJournalError):
        worker.dispatch(world.command)
    assert (world.sends, world.current) == (1, S.SENDING)

    restarted, _ = desk(world)
    with pytest.raises(TransitionError):
        restarted.dispatch(world.command)
    assert restarted.recover(world.command.command_id) is S.UNKNOWN
    with pytest.raises(TransitionError):
        restarted.dispatch(world.command)
    assert restarted.recover(world.command.command_id) is S.UNKNOWN  # un second redémarrage n'y change rien
    assert (world.sends, world.current) == (1, S.UNKNOWN)


@pytest.mark.parametrize("make", COMMANDS)
def test_an_expired_command_written_as_such_never_leaves(make: Callable[[], Command]) -> None:
    """``EXPIRED`` écrit, puis l'horloge recule sous l'échéance : la commande ne part plus."""
    world = World(make())
    worker, base = desk(world)
    late = world.command.expires_at
    assert journal(base, clock=world.clock).expire_overdue(world.command.account_ref, late) == (
        world.command.command_id,
    )
    assert world.now() < late  # l'horloge du répartiteur est sous l'échéance
    with pytest.raises(TransitionError):
        worker.dispatch(world.command)
    assert (world.sends, world.current) == (0, S.EXPIRED)
