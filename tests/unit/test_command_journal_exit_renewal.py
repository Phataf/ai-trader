"""Le passage d'une sortie à ``SENDING`` renouvelle aussi le bail, en une seule instruction. Double en mémoire ;
l'instruction elle-même se prouve dans ``tests/integration/test_pg_exit_renewal.py``, en CI.

- **Une sortie** (fermeture, réduction, stop, annulation) : passage et battement ensemble. La preuve date d'avant
  l'appel qui a réussi.
- **Une entrée**, et tout autre passage : l'instruction d'avant, au mot près, sans renouvellement.
- **Tout ou rien** : un refus, un délai ou une réponse perdue ne donnent aucune preuve, et ne prouvent aucune perte.
- **La ligne du bail tenue ailleurs** ne retient pas une sortie : elle s'écrit alors comme avant, sans renouvellement.
  Seule une attente de verrou, au premier appel, mène là : ni un refus du battement, ni une réponse perdue.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any, cast

import psycopg
import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import DBAPIError, OperationalError
from structlog.testing import capture_logs

from tests.command_journal_support import SETTINGS, A, Command, Fault, JournalBase, lost, refused, server_error
from tests.dispatch_support import cancelling, closing, entry, moving_stop, partial_closing
from tests.factories import NOW
from tests.mt5_support import FakeTime
from traderia.core.contracts.enums import ClockCheck, CommandStatus
from traderia.core.ids import uuid7
from traderia.core.ports import FixedClock
from traderia.storage.db.budget import ConnectorLease
from traderia.storage.db.command_journal import (
    CommandJournalError,
    CommandMoveRefusedError,
    MoveRefusal,
    PgCommandJournal,
)

pytestmark = pytest.mark.unit

S = CommandStatus
MOVE, BEAT = "tia.move_command(", "tia.heartbeat_connector_lease("
CALL_SECONDS = 3.0  # durée de chaque écriture : la preuve doit dater d'avant
EXITS = [closing, partial_closing, moving_stop, cancelling]
WAITED, RAISED = "ProcessInterrupts", "exec_stmt_raise"
"""Fonctions du serveur qui rendent ``55P03`` : celle qui coupe une attente de verrou, et celle d'un ``RAISE`` écrit en
PL/pgSQL, donc un refus du battement (constatées par ``test_pg_exit_renewal.py``)."""


def not_available(source_function: str | None) -> DBAPIError:
    class Told(psycopg.errors.LockNotAvailable):
        sqlstate = "55P03"
        diag = cast("Any", SimpleNamespace(source_function=source_function))

    return OperationalError("SELECT", {}, Told())


class LeasedBase(JournalBase):
    """La base du journal, avec un bail. ``row_held`` : une autre transaction tient la ligne du bail en partage ; le
    passage seul n'en dépend pas, le battement si. ``held_after`` : elle la prend après ce nombre d'écritures."""

    def __init__(self, command: Command, faults: Sequence[Fault | DBAPIError] = ()) -> None:
        super().__init__({command.command_id: S.PENDING}, faults)
        self.commands = {command.command_id: command}
        self.time = FakeTime()
        self.beats = 0
        self.row_held = False
        self.held_after: int | None = None
        self.told_by: str | None = WAITED

    def execute(self, statement: object, parameters: Mapping[str, Any] | None = None) -> Any:
        sql = str(statement)
        if MOVE in sql:
            self.time.sleep(CALL_SECONDS)
            self.row_held = self.row_held or len(self.writes()) == self.held_after
        if BEAT in sql and self.row_held:
            self.statements.append(sql)
            raise not_available(self.told_by)  # l'instruction entière est annulée
        answer = super().execute(statement, parameters)
        self.beats += BEAT in sql
        return answer

    def writes(self) -> list[str]:
        return [sql for sql in self.statements if MOVE in sql or BEAT in sql]


class Desk:
    def __init__(self, command: Command, faults: Sequence[Fault | DBAPIError] = ()) -> None:
        self.command = command
        self.base = LeasedBase(command, faults)
        self.lease = ConnectorLease(
            self.base.engine, "term-a", A, uuid7(), generation=4, monotonic=self.base.time.monotonic
        )
        self.lease.renewed(self.base.time.monotonic(), 4)
        self.first = self.lease.proven_at()
        self.base.time.sleep(12)
        self.journal = PgCommandJournal(
            self.lease, clock=FixedClock(NOW), settings=SETTINGS, clock_check=ClockCheck.UNQUALIFIED
        )

    def send(self) -> None:
        """Comme le répartiteur : l'état est lu, puis le passage est écrit."""
        assert self.journal.status(self.command.command_id) is S.PENDING
        self.journal.move(self.command.command_id, S.PENDING, S.SENDING, "appel")

    @property
    def state(self) -> CommandStatus:
        return self.base.states[self.command.command_id]


# --- le renouvellement ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("make", EXITS)
def test_the_move_of_an_exit_and_the_beat_are_one_statement(make: Any) -> None:
    desk = Desk(make())
    before = desk.base.time.monotonic()
    desk.send()
    (only,) = desk.base.writes()
    assert only.index(BEAT) < only.index(MOVE)  # le battement lit la ligne rendue par le passage : il vient après lui
    assert (desk.state, desk.base.beats) == (S.SENDING, 1)
    assert desk.lease.proven_at() == before  # ni l'instant de la réponse, ni l'ancienne preuve


def test_an_entry_keeps_the_former_statement_and_the_former_proof() -> None:
    desk, before = Desk(entry()), Desk(closing())
    desk.send()
    before.journal.move(before.command.command_id, S.PENDING, S.SENDING, "appel")  # état jamais lu : genre inconnu
    assert desk.base.writes() == before.base.writes()
    assert BEAT not in desk.base.writes()[0]
    assert (desk.base.beats, desk.lease.proven_at()) == (0, desk.first)


@pytest.mark.parametrize("after", [S.REJECTED, S.CANCELLED, S.EXPIRED])
def test_an_exit_that_does_not_leave_renews_nothing(after: CommandStatus) -> None:
    desk = Desk(closing())
    assert desk.journal.status(desk.command.command_id) is S.PENDING
    desk.journal.move(desk.command.command_id, S.PENDING, after, "motif")
    assert (desk.base.beats, desk.lease.proven_at()) == (0, desk.first)


@pytest.mark.parametrize("after", [S.FILLED, S.UNKNOWN, S.REJECTED])
def test_the_outcome_of_an_exit_renews_nothing(after: CommandStatus) -> None:
    desk = Desk(closing())
    desk.send()
    proven = desk.lease.proven_at()
    desk.journal.status(desk.command.command_id)
    desk.journal.move(desk.command.command_id, S.SENDING, after, "issue")
    assert (desk.base.beats, desk.lease.proven_at()) == (1, proven)


# --- tout ou rien -----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "faults",
    [
        [refused(MoveRefusal.LEASE_NOT_HELD)],
        [refused(MoveRefusal.LEASE_STALE)],
        [refused(MoveRefusal.STATE_CHANGED)],
        [server_error("57014")],
        [server_error("40P01")],
        [server_error("40001")],
        [server_error("53300")],
        [Fault.LOST_BEFORE] * 3,
        [Fault.LOST_AFTER] * 3,
    ],
    ids=[
        "bail-repris",
        "bail-perime",
        "etat-change",
        "delai",
        "interblocage",
        "conflit",
        "base-pleine",
        "jamais-ecrit",
        "sans-reponse",
    ],
)
def test_without_a_sure_answer_there_is_no_proof_and_no_loss(faults: list[Fault | DBAPIError]) -> None:
    desk = Desk(closing(), faults)
    with pytest.raises(CommandJournalError):
        desk.send()
    assert desk.lease.proven_at() == desk.first
    assert not desk.lease.excluded()
    assert all(BEAT in sql for sql in desk.base.writes())  # le passage seul ne s'essaie que ligne occupée (55P03)


def test_a_lost_answer_is_confirmed_by_the_next_call_and_the_proof_dates_from_that_call() -> None:
    desk = Desk(closing(), [Fault.LOST_AFTER])
    before = desk.base.time.monotonic()
    desk.send()
    assert desk.base.moves == [(S.PENDING, S.SENDING)]
    assert desk.base.calls[0] == desk.base.calls[1]
    assert desk.lease.proven_at() == before + CALL_SECONDS


# --- la ligne du bail tenue par une autre transaction -----------------------------------------------------------------


def test_a_lease_row_held_elsewhere_never_holds_an_exit() -> None:
    desk = Desk(closing())
    desk.base.row_held = True
    with capture_logs() as logs:
        desk.send()
    joint, alone = desk.base.writes()
    assert BEAT in joint and BEAT not in alone
    assert desk.base.moves == [(S.PENDING, S.SENDING)]
    assert desk.lease.proven_at() == desk.first  # la preuve d'avant : le contrôle final la juge
    assert not desk.lease.excluded()
    (told,) = [log for log in logs if log["event"] == "command_journal.exit_not_renewed"]
    assert (told["log_level"], told["command_id"]) == ("warning", str(desk.command.command_id))


def test_the_joint_statement_waits_for_a_lock_far_less_than_the_move_alone() -> None:
    desk = Desk(closing())
    desk.base.row_held = True
    desk.send()
    limits = [sql for sql in desk.base.statements if sql.startswith("SET LOCAL lock_timeout")]
    assert limits[-2:] == ["SET LOCAL lock_timeout = 250", "SET LOCAL lock_timeout = 2000"]


def test_a_move_alone_that_fails_too_is_refused_as_before() -> None:
    desk = Desk(closing(), [server_error("55P03")])
    desk.base.row_held = True
    with pytest.raises(CommandJournalError) as raised:
        desk.send()
    assert not isinstance(raised.value, CommandMoveRefusedError)
    assert (desk.state, desk.base.moves, desk.lease.excluded()) == (S.PENDING, [], False)


@pytest.mark.parametrize("told_by", [RAISED, None, "heap_lock_tuple"])
def test_a_refused_beat_never_opens_the_move_alone(told_by: str | None) -> None:
    """Le même code qu'une ligne occupée, mais un refus : rien ne part. Une cause absente ou inconnue non plus."""
    desk = Desk(closing())
    desk.base.row_held, desk.base.told_by = True, told_by
    with pytest.raises(CommandJournalError) as raised:
        desk.send()
    assert not isinstance(raised.value, CommandMoveRefusedError)
    (only,) = desk.base.writes()
    assert BEAT in only
    assert (desk.state, desk.base.moves, desk.lease.proven_at()) == (S.PENDING, [], desk.first)


@pytest.mark.parametrize("fault", [Fault.LOST_AFTER, Fault.LOST_BEFORE], ids=["ecrit", "jamais-ecrit"])
def test_a_row_held_after_a_lost_answer_lets_nothing_leave(fault: Fault) -> None:
    """Une réponse perdue veut dire « inconnu » : le passage a peut-être tenu. Rien ne part, et l'alerte le dit."""
    desk = Desk(closing(), [fault])
    desk.base.held_after = 1
    with capture_logs() as logs, pytest.raises(CommandJournalError):
        desk.send()
    assert len(desk.base.writes()) == 2 and all(BEAT in sql for sql in desk.base.writes())
    assert desk.state is (S.SENDING if fault is Fault.LOST_AFTER else S.PENDING)
    assert desk.lease.proven_at() == desk.first and not desk.lease.excluded()
    (told,) = [log for log in logs if log["log_level"] == "critical"]
    assert (told["event"], told["attempts"]) == ("command_journal.write_unconfirmed", 2)


def test_a_lost_answer_of_the_move_alone_lets_nothing_leave() -> None:
    """Ligne occupée au premier appel, puis la réponse du passage seul se perd : c'est encore « inconnu »."""
    desk = Desk(closing(), [Fault.LOST_AFTER])
    desk.base.row_held = True
    with capture_logs() as logs, pytest.raises(CommandJournalError):
        desk.send()
    assert [BEAT in sql for sql in desk.base.writes()] == [True, False, True]
    assert (desk.state, desk.lease.proven_at()) == (S.SENDING, desk.first)
    assert [log["event"] for log in logs if log["log_level"] == "critical"] == ["command_journal.write_unconfirmed"]


# --- la preuve --------------------------------------------------------------------------------------------------------


def lease() -> ConnectorLease:
    held = ConnectorLease(JournalBase({}).engine, "term-a", A, uuid7(), generation=4)
    held.renewed(10.0, 4)
    return held


def test_a_renewal_never_moves_the_proof_back() -> None:
    held = lease()
    held.renewed(8.0, 4)  # un battement plus récent a réussi entre-temps
    assert held.proven_at() == 10.0
    held.renewed(11.0, 4)
    assert held.proven_at() == 11.0


def test_a_renewal_of_another_generation_proves_nothing() -> None:
    held = lease()
    held.renewed(12.0, 3)
    assert held.proven_at() == 10.0


def test_an_excluded_process_gets_no_proof_back() -> None:
    held = lease()
    held.record_failure(server_error("55P03"), proves_loss=True)
    held.renewed(12.0, 4)
    assert held.excluded() and held.proven_at() is None


def test_a_renewal_gives_back_a_proof_erased_by_an_unknown_failure() -> None:
    held = lease()
    held.record_failure(lost())
    held.renewed(12.0, 4)
    assert held.proven_at() == 12.0


@pytest.mark.parametrize("by", ["départ", "battement"])
def test_no_proof_comes_back_after_the_release(by: str) -> None:
    """Un appel encore en cours dans un autre fil se termine après la libération : le bail est libre pour un successeur,
    donc aucune preuve ne revient. Une nouvelle prise la rend."""
    time = FakeTime()
    held: ConnectorLease

    class Slow:
        """La libération passe pendant le battement."""

        beating = False

        @contextmanager
        def begin(self) -> Iterator[Any]:
            yield self
            if self.beating:
                self.beating = False
                held.release()

        def execute(self, statement: Any, _parameters: Any = None) -> Any:
            self.beating = "heartbeat" in str(statement) and by == "battement" and held.proven_at() is not None
            return SimpleNamespace(scalar_one=lambda: 1)

    held = ConnectorLease(cast("Engine", Slow()), "terminal-a", "sim-a", uuid7(), monotonic=time.monotonic)
    held.acquire()
    if by == "départ":
        held.release()
        held.renewed(time.monotonic(), 1)
    else:
        held.heartbeat()
    assert held.proven_at() is None
    held.acquire()
    time.sleep(1.0)
    held.renewed(time.monotonic(), 1)
    assert held.proven_at() == time.monotonic()
