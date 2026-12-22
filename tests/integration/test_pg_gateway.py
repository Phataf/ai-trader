"""La passerelle d'un compte sur le journal durable réel (migration 0018), avec un courtier factice (jalon 1.7.3)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from uuid import UUID

import pytest

from tests.command_journal_support import SETTINGS
from tests.dispatch_support import Command
from tests.gateway_support import Desk
from tests.integration.pg_command_journal_support import (
    AT,
    age_heartbeat,
    closed,
    journal,
    lease,
    moved_stop,
    ordered,
    tamper,
    written,
)
from tests.pg_support import PgTestDatabase
from traderia.core.contracts.enums import ClockCheck, CommandStatus
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.gateway import GatewayClosedError
from traderia.storage.db.command_journal import (
    CommandMoveRefusedError,
    MoveRefusal,
    PgCommandJournal,
    nothing_was_written,
)

pytestmark = pytest.mark.integration

S = CommandStatus


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def account() -> str:
    return f"sim-{uuid.uuid4().hex[:12]}"


class Mirrored(PgCommandJournal):
    """Le journal réel ; ``states`` suit ses écritures, pour le courtier factice qui vérifie l'ordre des étapes."""

    states: dict[UUID, CommandStatus]

    def move(self, command_id: UUID, before: CommandStatus, after: CommandStatus, reason: str) -> None:
        super().move(command_id, before, after, reason)
        self.states[command_id] = after


def life(db: PgTestDatabase, account: str, *commands: Command) -> Desk:
    """Un processus neuf, qui prend le bail du compte."""
    clock = FixedClock(AT)
    the_journal = Mirrored(lease(db, account), clock=clock, settings=SETTINGS, clock_check=ClockCheck.UNQUALIFIED)
    the_journal.states = {c.command_id: the_journal.status(c.command_id) or S.PENDING for c in commands}
    return Desk(
        the_journal, the_journal.states, commands, clock=clock, account=account, nothing_written=nothing_was_written
    )


def test_the_commands_without_an_outcome_are_read_on_the_base(db: PgTestDatabase, account: str) -> None:
    the_journal = journal(db, account)
    ordered(db, account)  # jamais remise : elle n'est pas sans issue, elle attend
    sending, unknown, broken = (closed(db, account) for _ in range(3))
    filled = moved_stop(db, account)
    the_journal.through(sending, S.SENDING)
    the_journal.through(unknown, S.SENDING, S.UNKNOWN)
    the_journal.through(filled, S.SENDING, S.FILLED)
    the_journal.through(broken, S.SENDING, S.FILLED)
    tamper(db, "DELETE FROM tia.command_transitions WHERE command_id = :c AND seq = 2", broken)
    assert the_journal.unsettled(account) == {
        sending.command_id: S.SENDING,
        unknown.command_id: S.UNKNOWN,
        broken.command_id: None,
    }


def test_a_restarted_gateway_sends_the_exits_only(db: PgTestDatabase, account: str) -> None:
    """Le processus précédent est mort pendant un envoi. Rien ne part avant la reconstruction ; ensuite, la sortie part
    une fois, l'entrée est annulée, et la commande sans issue n'est jamais renvoyée."""
    left, exit_, order = closed(db, account), closed(db, account), ordered(db, account)
    journal(db, account).through(left, S.SENDING)
    age_heartbeat(db, account)
    desk = life(db, account, left, exit_, order)
    with pytest.raises(GatewayClosedError):
        desk.dispatcher.dispatch(exit_)
    assert desk.gateway.rebuild()
    assert written(db, left) == [(1, "SENDING"), (2, "UNKNOWN")]
    assert desk.dispatcher.dispatch(order) is S.CANCELLED
    assert desk.dispatcher.dispatch(exit_) is S.FILLED
    assert [(seq, state) for seq, state in written(db, order)] == [(1, "CANCELLED")]
    assert (desk.sends(left), desk.sends(exit_), desk.sends(order)) == (0, 1, 0)


def test_a_former_process_sends_nothing_more(db: PgTestDatabase, account: str) -> None:
    exit_ = closed(db, account)
    former = life(db, account, exit_)
    assert former.gateway.rebuild()
    age_heartbeat(db, account)
    lease(db, account)  # un autre processus reprend le compte
    with pytest.raises(CommandMoveRefusedError) as refused:
        former.dispatcher.dispatch(exit_)
    assert refused.value.refusal is MoveRefusal.LEASE_NOT_HELD
    assert not former.gateway.exits_open
    assert (former.sends(exit_), written(db, exit_)) == (0, [])
