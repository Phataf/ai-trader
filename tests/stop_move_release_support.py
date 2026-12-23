"""Banc de la levée d'un déplacement de stop sans issue (ADR 0048, amendement 1) : un connecteur, son terminal, sa base.

Le registre des issues inconnues, la passerelle et le répartiteur sont les vrais. Le terminal et la base sont des
doubles : le premier rend des lectures attestées ou les refuse, le second applique les refus de
``tia.release_stop_move`` dans le même ordre. Il ne prouve rien de PostgreSQL. Tout est ``SIMULATED``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from tests.dispatch_support import World
from tests.factories import NOW, command, management
from tests.gateway_support import MemoryJournal
from tests.modification_support import no_previous_modification
from tests.mt5_support import AuditTrail
from traderia.core.contracts import ManagementCommand, OrderCommand
from traderia.core.contracts.enums import CommandStatus, ManagementAction
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.mt5.attested_positions import AttestedPositions, UnprovenReadingError
from traderia.mt5.dispatch import Dispatcher
from traderia.mt5.gateway import AccountGateway
from traderia.mt5.reconcile import OutstandingBook, ReconcileQuery
from traderia.mt5.stop_move_releases import StopMoveReleases
from traderia.storage.db.stop_move_releases import (
    ReleasedStopMove,
    ReleaseRefusal,
    ReleaseRefusedError,
    StopMoveReleaseError,
    StopMoves,
    UnknownStopMove,
)

A = "xm-demo-a"
S = CommandStatus
TICKET = 555


def reading(
    *tickets: int, wall: float = 0, mono: float | None = None, took: float = 0, **over: Any
) -> AttestedPositions:
    """Lecture valable commencée ``wall`` secondes après ``NOW`` et longue de ``took`` secondes."""
    started = wall if mono is None else mono
    base: dict[str, Any] = {
        "account_ref": A,
        "reading_id": uuid4(),
        "started_at": NOW + timedelta(seconds=wall),
        "ended_at": NOW + timedelta(seconds=wall + took),
        "started": 100.0 + started,
        "ended": 100.0 + started + took,
        "session_epoch": 1,
        "lease_generation": 1,
        "tickets": frozenset(tickets),
    }
    return AttestedPositions(**{**base, **over})


class Terminal:
    """Ce que lit le connecteur. ``unproven`` : la prochaine lecture n'est pas valable."""

    def __init__(self, bench: ReleaseBench) -> None:
        self._bench = bench
        self.tickets: set[int] = set()
        self.epoch = self.generation = 1
        self.connected = True
        self.unproven = False
        self.reads = self.probes = 0

    def linked(self) -> bool:
        self.probes += 1
        return self.connected

    def read(self) -> AttestedPositions:
        self.reads += 1
        if self.unproven or not self.connected:
            raise UnprovenReadingError("texte-interne")
        now, mono = self._bench.clock.now(), self._bench.mono
        return AttestedPositions(
            account_ref=A,
            reading_id=uuid7(),
            started_at=now,
            ended_at=now,
            started=mono,
            ended=mono,
            session_epoch=self.epoch,
            lease_generation=self.generation,
            tickets=frozenset(self.tickets),
        )


class MemoryReleases:
    """``tia.stop_move_releases`` et sa seule voie d'écriture, en mémoire."""

    def __init__(self, journal: MemoryJournal, clock: FixedClock) -> None:
        self._journal, self._clock = journal, clock
        self.since: dict[UUID, datetime] = {}
        self.rows: dict[UUID, tuple[int, UUID, UUID]] = {}
        self.unreadable = self.unwritable = self.answer_lost = False
        self.late = 0.0  # retard de l'horloge de la base, en secondes

    def moves(self) -> StopMoves:
        if self.unreadable:
            raise StopMoveReleaseError("texte-interne")
        moved = [
            c
            for c in self._journal.commands.values()
            if isinstance(c, ManagementCommand) and c.action is ManagementAction.MOVE_STOP
        ]
        return StopMoves(
            pending=tuple(
                UnknownStopMove(c.command_id, c.position_ticket or 0, self.since[c.command_id])
                for c in moved
                if self._journal.states[c.command_id] is S.UNKNOWN and c.command_id not in self.rows
            ),
            released=tuple(ReleasedStopMove(key, row[0], (row[1], row[2])) for key, row in self.rows.items()),
        )

    def release(
        self, command_id: UUID, position_ticket: int, *, first: AttestedPositions, second: AttestedPositions
    ) -> None:
        if self.unwritable:
            raise StopMoveReleaseError("texte-interne")
        refusal = next(self._refusals(command_id, position_ticket, first, second), None)
        if refusal is not None:
            raise ReleaseRefusedError(refusal)
        self.rows.setdefault(command_id, (position_ticket, first.reading_id, second.reading_id))
        if self.answer_lost:
            self.answer_lost = False
            raise StopMoveReleaseError("texte-interne")

    def _refusals(
        self, command_id: UUID, ticket: int, first: AttestedPositions, second: AttestedPositions
    ) -> Iterator[ReleaseRefusal]:
        """Les refus de la fonction, dans son ordre : le premier compte."""
        wanted = self._journal.commands.get(command_id)
        if wanted is None:
            yield ReleaseRefusal.UNKNOWN_COMMAND
            return
        if not isinstance(wanted, ManagementCommand) or wanted.action is not ManagementAction.MOVE_STOP:
            yield ReleaseRefusal.NOT_A_STOP_MOVE
            return
        if wanted.position_ticket != ticket:
            yield ReleaseRefusal.OTHER_POSITION
        known = self.rows.get(command_id)
        if known is not None:
            if known != (ticket, first.reading_id, second.reading_id):
                yield ReleaseRefusal.RELEASE_FIXED
            return
        if self._journal.states[command_id] is not S.UNKNOWN:
            yield ReleaseRefusal.NOT_UNKNOWN
            return
        apart = (second.started_at - first.ended_at).total_seconds()
        if first.reading_id == second.reading_id or apart < 10 or first.started_at <= self.since[command_id]:
            yield ReleaseRefusal.READINGS_REFUSED
        if (second.ended_at - self._clock.now()).total_seconds() + self.late > 5:
            yield ReleaseRefusal.READING_IN_THE_FUTURE


class ReleaseBench:
    """Le journal, la base et le terminal survivent à ``restart`` ; le registre et la passerelle, non."""

    def __init__(self) -> None:
        self.clock, self.mono = FixedClock(NOW), 1000.0
        self.journal = MemoryJournal()
        self.base = MemoryReleases(self.journal, self.clock)
        self.terminal = Terminal(self)
        self.restart()

    # --- processus

    def restart(self, *, reopened: bool = True) -> None:
        """``reopened=False`` : le service a oublié de rouvrir au registre les commandes sans issue."""
        self.audit = AuditTrail()
        self.book = OutstandingBook(self.audit)
        for command_id, state in self.journal.states.items():
            if state is S.UNKNOWN and reopened:
                query, ticket = self._kept(command_id)
                self.book.reopen(command_id, query, opened_at=self.clock.now(), stop_move_of=ticket)
        self.releases = StopMoveReleases(
            account_ref=A,
            store=self.base,
            reader=self.terminal,
            outstanding=self.book,
            monotonic=lambda: self.mono,
        )
        self.gateway = AccountGateway(
            self.journal,
            account_ref=A,
            reread=lambda: None,
            book_open=lambda account_ref: True,
            entry_gate=lambda account_ref: ("issue inconnue",) if self.book.blocking else (),
            nothing_written=lambda error: False,
            clock=self.clock,
            released=lambda: self.releases.released_commands,
        )
        assert self.gateway.rebuild()

    def _kept(self, command_id: UUID) -> tuple[ReconcileQuery, int | None]:
        """Ce que le journal garde d'une commande : sa requête, et la position dont elle déplaçait le stop."""
        wanted = self.journal.commands[command_id]
        query = ReconcileQuery(
            comment=wanted.comment,
            magic=wanted.magic,
            symbol=wanted.symbol,
            volume=Decimal("0.01"),
            window_start=0,
            window_end=60,
        )
        if isinstance(wanted, ManagementCommand) and wanted.action is ManagementAction.MOVE_STOP:
            return query, wanted.position_ticket
        return query, None

    # --- commandes

    def lost(self, action: ManagementAction = ManagementAction.MOVE_STOP, ticket: int = TICKET) -> ManagementCommand:
        """Commande de gestion partie, dont la réponse s'est perdue."""
        over: dict[str, Any] = {} if action is ManagementAction.MOVE_STOP else {"new_stop_loss": None}
        if action is ManagementAction.CANCEL_PENDING:
            over |= {"position_ticket": None, "order_ticket": 777, "position_side": None}
            over |= {"position_volume_lots": None, "current_stop_loss": None}
        elif action is ManagementAction.PARTIAL_CLOSE:
            over |= {"position_ticket": ticket, "close_volume_lots": Decimal("0.01")}
        else:
            over |= {"position_ticket": ticket}
        wanted = management(action=action, account_ref=A, **over)
        self._unknown(wanted)
        return wanted

    def lost_entry(self) -> OrderCommand:
        wanted = command(account_ref=A)
        self._unknown(wanted)
        return wanted

    def _unknown(self, wanted: ManagementCommand | OrderCommand) -> None:
        self.journal.commands[wanted.command_id] = wanted
        self.journal.states[wanted.command_id] = S.UNKNOWN
        self.base.since[wanted.command_id] = self.clock.now()
        query, ticket = self._kept(wanted.command_id)
        self.book.open(wanted.command_id, query, opened_at=self.clock.now(), stop_move_of=ticket)

    def dispatched(self, wanted: ManagementCommand | OrderCommand) -> bool:
        """``True`` : la commande est partie au courtier."""
        self.journal.commands[wanted.command_id] = wanted
        self.journal.states[wanted.command_id] = S.PENDING
        world = World(wanted)
        world.states, world.clock = self.journal.states, self.clock
        self.gateway.open_entries()
        Dispatcher(
            journal=self.gateway,
            verify=lambda sent: (),
            prepare=world.prepare,
            entry_doubts=self.gateway.entry_doubts,
            stop_move_unknown=self.releases.stop_move_unknown,
            stop_state=world.stop_state,
            clock=self.clock,
            modifications=no_previous_modification(),
        ).dispatch(wanted)
        return world.sends == 1

    def _dates(self) -> dict[str, Any]:
        now = self.clock.now()
        return {"account_ref": A, "created_at": now, "expires_at": now + timedelta(seconds=30)}

    def entry_leaves(self) -> bool:
        return self.dispatched(command(**self._dates()))

    def exit_leaves(self, ticket: int = TICKET) -> bool:
        wanted = management(action=ManagementAction.CLOSE, new_stop_loss=None, position_ticket=ticket, **self._dates())
        return self.dispatched(wanted)

    def stop_move_leaves(self, ticket: int = TICKET) -> bool:
        return self.dispatched(management(position_ticket=ticket, **self._dates()))

    # --- temps

    def pass_time(self, seconds: float, *, mono: float | None = None) -> None:
        self.clock.advance(seconds)
        self.mono += seconds if mono is None else mono

    def pair(self) -> None:
        """Deux lectures à 10 secondes, précédées d'une seconde : commencées après l'issue inconnue."""
        self.pass_time(1)
        self.releases.run()
        self.pass_time(10)
        self.releases.run()

    def released(self, wanted: ManagementCommand) -> bool:
        return wanted.command_id in self.base.rows
