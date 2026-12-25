"""Exécution partielle et reliquat ouvert (ADR 0045, constat C9 de la recette verticale).

Une exécution partielle n'est réglée que si elle est définitive : réponse directe (un ordre au marché part en FOK ou en
IOC, le reliquat est annulé), ou réconciliation dont le résultat est ``final``. Un reliquat encore ouvert laisse la
commande ``UNKNOWN`` au journal et son entrée au registre des issues inconnues, qui bloque les entrées. Rien n'est
jamais renvoyé. Le journal et le registre disent toujours la même chose. Historique figé ou courtier factice : tout
est ``SIMULATED``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from uuid import UUID

import pytest

from tests.dispatch_support import (
    Answer,
    Command,
    CrashError,
    World,
    closing,
    entry,
    moving_stop,
    partial_closing,
    pending_entry,
)
from tests.modification_support import no_previous_modification
from tests.mt5_support import AuditTrail
from tests.unit.test_mt5_reconcile import VOLUME, History, deal, order, query
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ids import uuid7
from traderia.core.ports import OrderState
from traderia.mt5.dispatch import Dispatcher, TransitionError, check_transition, settled_status
from traderia.mt5.reconcile import (
    OutstandingBook,
    OutstandingError,
    ReconcileQuery,
    ReconcileResult,
    ReconcileStatus,
    reconcile,
)

pytestmark = pytest.mark.unit

S = CommandStatus
HALF = VOLUME / 2
EXECUTING: tuple[Callable[[], Command], ...] = (entry, closing, partial_closing)


def dispatcher(world: World, book: OutstandingBook | None = None) -> Dispatcher:
    """La passerelle ; avec un registre, ses doutes et ses déplacements de stop sont ceux du registre."""
    return Dispatcher(
        journal=world,
        verify=world.verify,
        prepare=world.prepare,
        entry_doubts=world.entry_doubts if book is None else (lambda _: ("issue inconnue",) if book.blocking else ()),
        stop_move_unknown=world.stop_move_unknown if book is None else book.stop_move_unknown,
        stop_state=world.stop_state,
        clock=world.clock,
        modifications=no_previous_modification(),
    )


def unknown(make: Callable[[], Command]) -> tuple[World, Dispatcher, OutstandingBook, AuditTrail, UUID]:
    """Une commande qui exécute un volume, partie sans réponse : ``UNKNOWN`` au journal, ouverte au registre."""
    world = World(make(), Answer.LOST_EXECUTED)
    gateway = dispatcher(world)
    assert gateway.dispatch(world.command) is S.UNKNOWN
    audit = AuditTrail()
    book = OutstandingBook(audit)
    book.open(world.command.command_id, query(), opened_at=world.now(), stop_move_of=None)
    return world, gateway, book, audit, world.command.command_id


def open_remainder() -> History:
    return History(pending=(order(state=OrderState.PARTIAL, done=False, remaining=HALF),), deals=(deal(volume=HALF),))


def closed_remainder() -> History:
    return History(done=(order(state=OrderState.CANCELED, remaining=HALF),), deals=(deal(volume=HALF),))


# ----------------------------------------------------------------------------------------------- machine à états


def test_reconciliation_may_now_lead_from_unknown_to_partially_filled() -> None:
    check_transition(S.UNKNOWN, S.PARTIALLY_FILLED)


@pytest.mark.parametrize("after", list(CommandStatus))
def test_partially_filled_stays_final(after: CommandStatus) -> None:
    with pytest.raises(TransitionError):
        check_transition(S.PARTIALLY_FILLED, after)


# --------------------------------------------------------------------------------- a) réponse directe ou relue


@pytest.mark.parametrize("make", EXECUTING)
def test_a_partial_answer_is_final_at_once_and_sent_only_once(make: Callable[[], Command]) -> None:
    world = World(make(), Answer.PARTIAL)
    assert dispatcher(world).dispatch(world.command) is S.PARTIALLY_FILLED
    assert world.sends == 1


@pytest.mark.parametrize("make", EXECUTING)
def test_a_final_partial_found_by_reconciliation_settles_journal_and_register(make: Callable[[], Command]) -> None:
    world, gateway, book, audit, command_id = unknown(make)
    found = reconcile(closed_remainder(), query())
    assert (found.status, found.final, found.filled_volume) == (ReconcileStatus.PARTIALLY_FILLED, True, HALF)
    assert gateway.settle(world.command, found) is S.PARTIALLY_FILLED
    assert book.record(command_id, found)
    assert not book.blocking
    assert audit.events[-1][1] == "order.reconciled"
    assert world.moves[-1] == (S.UNKNOWN, S.PARTIALLY_FILLED)


def test_a_bare_reconciliation_status_is_never_taken_as_final() -> None:
    """Sans le résultat complet, rien ne dit que le reliquat est clos : la commande reste ``UNKNOWN``."""
    assert settled_status(ReconcileStatus.PARTIALLY_FILLED) is S.UNKNOWN
    world, gateway, *_ = unknown(entry)
    assert gateway.settle(world.command, ReconcileStatus.PARTIALLY_FILLED) is S.UNKNOWN


# ------------------------------------------------------------------------------------------- c) reliquat ouvert


@pytest.mark.parametrize("make", EXECUTING)
def test_a_partial_with_an_open_remainder_never_closes_the_register(make: Callable[[], Command]) -> None:
    """Le cœur du défaut C9 : un ``PARTIALLY_FILLED`` non final ne ferme rien."""
    world, gateway, book, audit, command_id = unknown(make)
    found = reconcile(open_remainder(), query())
    assert (found.status, found.final) == (ReconcileStatus.PARTIALLY_FILLED, False)
    assert gateway.settle(world.command, found) is S.UNKNOWN
    assert not book.record(command_id, found)
    assert book.blocking
    assert audit.events[-1][1] == "order.reconciliation.open"
    assert world.current is S.UNKNOWN


def test_the_open_remainder_holds_entries_until_it_is_closed() -> None:
    world, gateway, book, _, command_id = unknown(entry)
    for _ in range(3):  # relire tant que le reliquat reste ouvert : rien ne change
        found = reconcile(open_remainder(), query())
        assert gateway.settle(world.command, found) is S.UNKNOWN
        assert not book.record(command_id, found)
    later = World(entry())
    assert dispatcher(later, book).dispatch(later.command) is S.CANCELLED
    assert later.sends == 0
    found = reconcile(closed_remainder(), query())
    assert gateway.settle(world.command, found) is S.PARTIALLY_FILLED
    assert book.record(command_id, found)
    after = World(entry())
    assert dispatcher(after, book).dispatch(after.command) is S.FILLED


def test_a_remainder_executed_in_full_later_is_filled() -> None:
    world, gateway, book, _, command_id = unknown(entry)
    assert gateway.settle(world.command, reconcile(open_remainder(), query())) is S.UNKNOWN
    whole = History(done=(order(),), deals=(deal(volume=HALF), deal(71, volume=HALF)))
    found = reconcile(whole, query())
    assert (found.status, found.filled_volume) == (ReconcileStatus.FILLED, VOLUME)
    assert gateway.settle(world.command, found) is S.FILLED
    assert book.record(command_id, found)


# -------------------------------------------------------------------------- d) le journal et le registre s'accordent


@pytest.mark.parametrize("final", [True, False])
@pytest.mark.parametrize("status", list(ReconcileStatus))
def test_journal_and_register_always_agree(status: ReconcileStatus, final: bool) -> None:
    """Une commande qui exécute un volume reste ``UNKNOWN`` au journal si et seulement si son entrée reste ouverte."""
    found = ReconcileResult(status, query(), final=final)
    book = OutstandingBook(AuditTrail())
    command_id = uuid7()
    book.open(command_id, query(), opened_at=World(entry()).now(), stop_move_of=None)
    closes = book.record(command_id, found)
    assert closes is (settled_status(found) is not S.UNKNOWN)


# ----------------------------------------------------------------------------------------- b) ordre en attente


def test_a_pending_order_found_by_reconciliation_is_sent_and_leaves_the_register() -> None:
    world, gateway, book, _, command_id = unknown(pending_entry)
    resting = History(pending=(order(state=OrderState.PLACED, done=False),))
    found = reconcile(resting, query())
    assert (found.status, found.final) == (ReconcileStatus.PENDING, False)
    assert gateway.settle(world.command, found) is S.SENT
    assert book.record(command_id, found)
    assert resting.open_orders() == resting.pending  # l'ordre reste lu chez le courtier, hors du registre


# ------------------------------------------------------------------------------- e) jamais de renvoi


@pytest.mark.parametrize("history", [open_remainder(), closed_remainder()], ids=["ouvert", "clos"])
def test_nothing_is_ever_sent_again_while_or_after_reconciling(history: History) -> None:
    world, gateway, book, _, command_id = unknown(entry)
    assert world.sends == 1
    found = reconcile(history, query())
    gateway.settle(world.command, found)
    book.record(command_id, found)
    assert world.sends == 1
    with pytest.raises(TransitionError):
        gateway.dispatch(world.command)
    assert world.sends == 1


# ------------------------------------------------------------------- f) les sorties protectrices restent permises


@pytest.mark.parametrize("make", [closing, partial_closing])
def test_an_exit_passes_while_a_remainder_is_awaited(make: Callable[[], Command]) -> None:
    _, _, book, _, command_id = unknown(entry)
    book.record(command_id, reconcile(open_remainder(), query()))
    assert book.blocking
    exit_ = World(make())
    assert dispatcher(exit_, book).dispatch(exit_.command) in {S.FILLED, S.PARTIALLY_FILLED}
    assert exit_.sends == 1


def test_a_second_stop_move_waits_for_the_first_while_a_remainder_is_awaited() -> None:
    first = World(moving_stop(), Answer.LOST_EXECUTED)
    assert dispatcher(first).dispatch(first.command) is S.UNKNOWN
    book = OutstandingBook(AuditTrail())
    assert isinstance(first.command, ManagementCommand) and first.command.position_ticket is not None
    ticket = first.command.position_ticket
    book.open(first.command.command_id, query(), opened_at=first.now(), stop_move_of=ticket)
    second = World(moving_stop())
    assert dispatcher(second, book).dispatch(second.command) is S.CANCELLED
    assert second.sends == 0
    assert second.reasons[-1] == "déplacement de stop précédent à l'issue inconnue"


# ------------------------------------------------------------------------ d) reprise : le registre se déduit du journal


class JournalKeeps:
    """Double du journal durable (1.7.3) : pour chaque commande ``UNKNOWN``, ce qu'il en garde."""

    def __init__(self) -> None:
        self.kept: dict[UUID, tuple[ReconcileQuery, datetime, int | None]] = {}

    def unknown(self) -> tuple[tuple[UUID, ReconcileQuery, datetime, int | None], ...]:
        return tuple((command_id, *kept) for command_id, kept in self.kept.items())


def restart(journal: JournalKeeps) -> tuple[OutstandingBook, AuditTrail]:
    """Après un arrêt, le registre en mémoire est perdu : il se rouvre depuis le journal."""
    audit = AuditTrail()
    book = OutstandingBook(audit)
    for command_id, kept_query, sending_at, stop_move_of in journal.unknown():
        book.reopen(command_id, kept_query, opened_at=sending_at, stop_move_of=stop_move_of)
    return book, audit


def test_after_a_restart_the_register_holds_what_it_held_before() -> None:
    world, _, book, _, command_id = unknown(entry)
    book.record(command_id, reconcile(open_remainder(), query()))
    mover = World(moving_stop(), Answer.LOST_EXECUTED)
    assert dispatcher(mover).dispatch(mover.command) is S.UNKNOWN
    assert isinstance(mover.command, ManagementCommand) and mover.command.position_ticket is not None
    ticket = mover.command.position_ticket
    stop_query = query(comment=mover.command.comment)
    book.open(mover.command.command_id, stop_query, opened_at=mover.now(), stop_move_of=ticket)
    journal = JournalKeeps()
    journal.kept[command_id] = (query(), world.moved_at, None)
    journal.kept[mover.command.command_id] = (stop_query, mover.moved_at, ticket)

    rebuilt, audit = restart(journal)
    assert rebuilt.blocking is book.blocking is True
    assert {e.command_id for e in rebuilt.entries()} == {e.command_id for e in book.entries()}
    assert rebuilt.stop_move_unknown(ticket) and not rebuilt.stop_move_unknown(ticket + 1)
    assert all(e.last is None for e in rebuilt.entries())  # le dernier résultat lu ne survit pas : relire
    assert [e[1] for e in audit.events] == ["order.outcome.unknown_restored"] * 2
    later = World(entry())
    assert dispatcher(later, rebuilt).dispatch(later.command) is S.CANCELLED


def test_after_a_restart_the_open_remainder_still_settles_only_when_closed() -> None:
    world, gateway, book, _, command_id = unknown(entry)
    book.record(command_id, reconcile(open_remainder(), query()))
    journal = JournalKeeps()
    journal.kept[command_id] = (query(), world.moved_at, None)
    rebuilt, _ = restart(journal)
    found = reconcile(open_remainder(), query())
    assert gateway.settle(world.command, found) is S.UNKNOWN
    assert not rebuilt.record(command_id, found)
    found = reconcile(closed_remainder(), query())
    assert gateway.settle(world.command, found) is S.PARTIALLY_FILLED
    assert rebuilt.record(command_id, found) and not rebuilt.blocking
    assert world.sends == 1


def caught_after_execution() -> World:
    """Mort du processus pendant l'appel, après l'exécution chez le courtier : le premier point d'arrêt qui laisse
    ``SENDING`` au journal et la demande exécutée."""
    for crash_at in range(1, 30):
        world = World(entry(), Answer.LOST_EXECUTED)
        world.restart(crash_at=crash_at)
        with pytest.raises(CrashError):
            dispatcher(world).dispatch(world.command)
        if world.current is S.SENDING and world.executed:
            return world
    raise AssertionError("aucun point d'arrêt après l'exécution")


def test_a_command_caught_while_sending_reopens_as_unknown_after_the_restart() -> None:
    world = caught_after_execution()
    assert world.current is S.SENDING and world.executed and world.sends == 1
    world.restart()
    assert dispatcher(world).recover(world.command.command_id) is S.UNKNOWN
    journal = JournalKeeps()
    journal.kept[world.command.command_id] = (query(), world.moved_at, None)
    rebuilt, _ = restart(journal)
    assert rebuilt.blocking
    assert world.sends == 1


def test_a_reopened_command_is_never_reopened_twice() -> None:
    book = OutstandingBook(AuditTrail())
    command_id = uuid7()
    book.reopen(command_id, query(), opened_at=World(entry()).now(), stop_move_of=None)
    with pytest.raises(OutstandingError, match="déjà"):
        book.reopen(command_id, query(), opened_at=World(entry()).now(), stop_move_of=None)
