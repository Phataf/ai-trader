"""Levée d'un déplacement de stop sur PostgreSQL (ADR 0048, amendement 1, § 3) : ce que seule la base prouve.

La fonction revérifie tout elle-même, et ``tia.move_command`` ne laisse partir une entrée que si chaque commande sans
issue du compte est un déplacement de stop levé. Un compte neuf par essai, bases jetables, données fictives.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.integration.pg_command_journal_support import (
    AT,
    Command,
    age_heartbeat,
    closed,
    journal,
    lease,
    managed,
    moved_stop,
    ordered,
    refused_send,
)
from tests.pg_support import PgTestDatabase
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus, ManagementAction
from traderia.core.ids import uuid7
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.attested_positions import AttestedPositions
from traderia.storage.db.budget import ConnectorLease
from traderia.storage.db.command_journal import MoveRefusal
from traderia.storage.db.stop_move_releases import (
    PgStopMoveReleases,
    ReleaseRefusal,
    ReleaseRefusedError,
    StopMoveReleaseError,
)

pytestmark = pytest.mark.integration

S = CommandStatus
R = ReleaseRefusal
TICKET = 555
SEQUEL = (S.SENDING, S.UNKNOWN)


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def account() -> str:
    return f"sim-{uuid.uuid4().hex[:12]}"


def seen(account: str, start: float, *, took: float = 0, **over: Any) -> AttestedPositions:
    """Lecture commencée ``start`` secondes après l'issue inconnue."""
    base: dict[str, Any] = {
        "account_ref": account,
        "reading_id": uuid7(),
        "started_at": AT + timedelta(seconds=start),
        "ended_at": AT + timedelta(seconds=start + took),
        "started": start,
        "ended": start + took,
        "session_epoch": 1,
        "lease_generation": 1,
        "tickets": frozenset(),
    }
    return AttestedPositions(**{**base, **over})


class Case:
    """Un connecteur qui tient le bail du compte, et un déplacement de stop dont la réponse s'est perdue."""

    def __init__(self, db: PgTestDatabase, account: str, *states: S, make: Callable[..., Command] = moved_stop) -> None:
        self.db, self.account = db, account
        self.held = lease(db, account)
        self.journal = journal(db, account, held=self.held)
        self.moved = make(db, account)
        self.journal.through(self.moved, *(states or SEQUEL))
        self.releases = PgStopMoveReleases(self.held)
        self.first, self.second = seen(account, 1), seen(account, 11)

    def release(
        self,
        *,
        first: AttestedPositions | None = None,
        second: AttestedPositions | None = None,
        ticket: int = TICKET,
        command_id: uuid.UUID | None = None,
    ) -> None:
        self.releases.release(
            command_id or self.moved.command_id, ticket, first=first or self.first, second=second or self.second
        )

    def refused(self, **over: Any) -> ReleaseRefusal:
        with pytest.raises(ReleaseRefusedError) as raised:
            self.release(**over)
        return raised.value.refusal

    def rows(self) -> list[Any]:
        with self.db.engine.connect() as admin:
            found = admin.execute(
                text("SELECT * FROM tia.stop_move_releases WHERE account_ref = :a"), {"a": self.account}
            )
            return list(found.all())


@pytest.fixture
def case(db: PgTestDatabase, account: str) -> Case:
    return Case(db, account)


# --- la levée ---------------------------------------------------------------------------------------------------------


def test_a_release_lets_an_entry_leave_and_changes_no_state(db: PgTestDatabase, account: str, case: Case) -> None:
    entry = ordered(db, account)
    assert refused_send(case.journal, entry) is MoveRefusal.JOURNAL_UNCERTAIN
    case.release()
    case.journal.through(entry, S.SENDING)
    assert case.journal.status(case.moved.command_id) is S.UNKNOWN
    assert case.moved.command_id in case.journal.unsettled(account)  # le décompte des issues inconnues ne change pas


def test_a_release_keeps_both_readings_and_its_author(account: str, case: Case) -> None:
    case.release()
    [row] = case.rows()
    assert (row.command_id, row.account_ref, row.position_ticket) == (case.moved.command_id, account, TICKET)
    assert (row.first_reading_id, row.first_started_at, row.first_ended_at) == (
        case.first.reading_id,
        case.first.started_at,
        case.first.ended_at,
    )
    assert (row.second_reading_id, row.second_started_at, row.second_ended_at) == (
        case.second.reading_id,
        case.second.started_at,
        case.second.ended_at,
    )
    assert (row.process_id, row.generation) == (case.held.process_id, case.held.token())
    assert (row.session_epoch, row.data_origin) == (1, "SIMULATED")


def test_the_connector_reads_what_waits_then_what_is_released(case: Case) -> None:
    [waiting] = case.releases.moves().pending
    assert (waiting.command_id, waiting.position_ticket, waiting.unknown_since) == (case.moved.command_id, TICKET, AT)
    assert case.releases.moves().released == ()
    case.release()
    found = case.releases.moves()
    [released] = found.released
    assert found.pending == ()
    assert (released.command_id, released.position_ticket) == (case.moved.command_id, TICKET)
    assert released.reading_ids == (case.first.reading_id, case.second.reading_id)


# --- rejeu ------------------------------------------------------------------------------------------------------------


def test_the_same_release_written_again_changes_nothing(case: Case) -> None:
    case.release()
    before = case.rows()
    case.release()
    assert case.rows() == before


def test_another_pair_of_readings_is_refused_once_released(case: Case, account: str) -> None:
    case.release()
    assert case.refused(second=seen(account, 21)) is R.RELEASE_FIXED
    assert len(case.rows()) == 1


def test_simultaneous_releases_leave_one_row(case: Case, account: str) -> None:
    seconds = [seen(account, 11 + n) for n in range(4)]
    start = threading.Barrier(len(seconds))
    answers: list[ReleaseRefusal | None] = []

    def write(second: AttestedPositions) -> None:
        start.wait(10)
        try:
            case.release(second=second)
        except ReleaseRefusedError as error:
            answers.append(error.refusal)
        else:
            answers.append(None)

    threads = [threading.Thread(target=write, args=(second,)) for second in seconds]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)
    assert sorted(map(str, answers)) == sorted(map(str, [None, *[R.RELEASE_FIXED] * 3]))
    assert len(case.rows()) == 1


# --- refus ------------------------------------------------------------------------------------------------------------


def test_an_unknown_command_is_refused(case: Case) -> None:
    assert case.refused(command_id=uuid7()) is R.UNKNOWN_COMMAND


@pytest.mark.parametrize("action", [ManagementAction.CLOSE, ManagementAction.PARTIAL_CLOSE])
def test_another_management_command_is_never_released(
    db: PgTestDatabase, account: str, action: ManagementAction
) -> None:
    def make(base: PgTestDatabase, ref: str) -> ManagementCommand:
        volume = {"close_volume_lots": "0.01"} if action is ManagementAction.PARTIAL_CLOSE else {}
        return managed(base, ref, action, **volume)

    case = Case(db, account, make=make)
    assert case.refused() is R.NOT_A_STOP_MOVE
    assert refused_send(case.journal, ordered(db, account)) is MoveRefusal.JOURNAL_UNCERTAIN


def test_a_cancellation_and_an_entry_are_never_released(db: PgTestDatabase, account: str) -> None:
    def cancelled(base: PgTestDatabase, ref: str) -> ManagementCommand:
        nothing = dict.fromkeys(("position_ticket", "position_side", "position_volume_lots", "current_stop_loss"))
        return managed(base, ref, ManagementAction.CANCEL_PENDING, order_ticket=777, **nothing)

    case = Case(db, account, make=cancelled)
    assert case.refused() is R.NOT_A_STOP_MOVE
    case = Case(db, f"{account}-e", make=ordered)
    assert case.refused() is R.NOT_A_STOP_MOVE


def test_another_position_is_refused(case: Case) -> None:
    assert case.refused(ticket=TICKET + 1) is R.OTHER_POSITION


@pytest.mark.parametrize("states", [(), (S.SENDING,), (S.SENDING, S.SENT), (S.SENDING, S.UNKNOWN, S.SENT)])
def test_only_an_unknown_outcome_is_released(db: PgTestDatabase, account: str, states: tuple[S, ...]) -> None:
    case = Case(db, account)
    other = moved_stop(db, account)
    case.journal.through(other, *states)
    assert case.refused(command_id=other.command_id) is R.NOT_UNKNOWN


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ({"start": 0}, {"start": 11}),  # commencée à l'instant de l'issue inconnue
        ({"start": -1}, {"start": 11}),
        ({"start": 1}, {"start": 10.9}),
        ({"start": 1, "took": 2}, {"start": 12.9}),  # de la fin de l'une au début de l'autre
        ({"start": 11}, {"start": 1}),
    ],
)
def test_readings_that_prove_nothing_are_refused(
    case: Case, account: str, first: dict[str, float], second: dict[str, float]
) -> None:
    assert case.refused(first=seen(account, **first), second=seen(account, **second)) is R.READINGS_REFUSED


def test_the_same_reading_twice_is_refused(case: Case, account: str) -> None:
    again = seen(account, 11, reading_id=case.first.reading_id)
    assert case.refused(second=again) is R.READINGS_REFUSED


def test_ten_seconds_from_end_to_start_are_enough(case: Case, account: str) -> None:
    case.release(first=seen(account, 1, took=2), second=seen(account, 13, took=2))
    assert len(case.rows()) == 1


@pytest.mark.parametrize(("ahead", "accepted"), [(3, True), (60, False)])
def test_a_reading_dated_after_the_clock_of_the_base_is_refused(
    db: PgTestDatabase, case: Case, account: str, ahead: int, accepted: bool
) -> None:
    with db.engine.connect() as admin:
        now: datetime = admin.execute(text("SELECT clock_timestamp()")).scalar_one()
    end = now + timedelta(seconds=ahead)
    late = seen(account, 11, started_at=end, ended_at=end)
    if accepted:
        case.release(second=late)
    else:
        assert case.refused(second=late) is R.READING_IN_THE_FUTURE


# --- bail -------------------------------------------------------------------------------------------------------------


def test_a_stale_lease_releases_nothing(db: PgTestDatabase, case: Case, account: str) -> None:
    age_heartbeat(db, account)
    assert case.refused() is R.LEASE_STALE


def test_a_lease_taken_by_another_process_releases_nothing(db: PgTestDatabase, case: Case, account: str) -> None:
    age_heartbeat(db, account)
    ConnectorLease(db.as_role("tia_exec"), f"term-{account}", account, uuid.uuid4()).acquire()
    assert case.refused() is R.LEASE_NOT_HELD


def test_the_lease_of_another_account_releases_nothing(db: PgTestDatabase, case: Case, account: str) -> None:
    other = PgStopMoveReleases(lease(db, f"{account}-b"))
    with pytest.raises(ReleaseRefusedError) as raised:
        other.release(case.moved.command_id, TICKET, first=case.first, second=case.second)
    assert raised.value.refusal is R.LEASE_NOT_HELD


def test_a_lease_never_taken_is_refused_before_the_base(db: PgTestDatabase, case: Case, account: str) -> None:
    unheld = ConnectorLease(db.as_role("tia_exec"), f"term-{account}", account, uuid.uuid4())
    with pytest.raises(ReleaseRefusedError):
        PgStopMoveReleases(unheld).release(case.moved.command_id, TICKET, first=case.first, second=case.second)


# --- ce que la levée ne libère pas ------------------------------------------------------------------------------------


@pytest.mark.parametrize("make", [closed, moved_stop, ordered])
@pytest.mark.parametrize("states", [(S.SENDING,), (S.SENDING, S.UNKNOWN)])
def test_another_command_without_an_outcome_still_blocks(
    db: PgTestDatabase, account: str, case: Case, make: Callable[..., Command], states: tuple[S, ...]
) -> None:
    other = make(db, account)
    if make is not ordered:
        case.journal.through(other, *states)
        case.release()
    else:
        case.release()
        case.journal.through(other, *states)
    assert refused_send(case.journal, ordered(db, account)) is MoveRefusal.JOURNAL_UNCERTAIN


def test_an_exit_never_reads_the_release(db: PgTestDatabase, account: str, case: Case) -> None:
    case.journal.through(closed(db, account), S.SENDING, S.FILLED)
    case.release()
    case.journal.through(closed(db, account), S.SENDING, S.FILLED)


def test_after_a_restart_the_release_still_holds(db: PgTestDatabase, account: str, case: Case) -> None:
    case.release()
    age_heartbeat(db, account)
    held = ConnectorLease(db.as_role("tia_exec"), f"term-{account}", account, uuid.uuid4())
    held.acquire()
    journal(db, account, held=held).through(ordered(db, account), S.SENDING)


# --- provenance -------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("origin", ["XM_REAL", "EXTERNAL_HISTORICAL"])
def test_even_the_administrator_writes_no_other_origin(db: PgTestDatabase, case: Case, origin: str) -> None:
    insert = text(
        "INSERT INTO tia.stop_move_releases (command_id, account_ref, position_ticket, first_reading_id, "
        "first_started_at, first_ended_at, second_reading_id, second_started_at, second_ended_at, session_epoch, "
        "process_id, generation, data_origin) VALUES (:c, :a, 555, :c, :t, :t, :p, :u, :u, 1, :p, 1, :o)"
    )
    values = {"c": case.moved.command_id, "a": case.account, "t": AT, "u": AT + timedelta(seconds=10)}
    for allowed in (origin, "SIMULATED"):
        given = {**values, "p": case.held.process_id, "o": allowed}
        if allowed == "SIMULATED":
            with db.engine.begin() as admin:
                admin.execute(insert, given)
        else:
            with pytest.raises(DBAPIError, match=r"refusée dans tia\.stop_move_releases"), db.engine.begin() as admin:
                admin.execute(insert, given)


# --- droits -----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("role", ["tia_control", "tia_ui", "tia_ops", "tia_strategy"])
def test_only_the_connector_calls_the_function(db: PgTestDatabase, case: Case, role: str) -> None:
    case.held.engine = db.as_role(role)
    with pytest.raises(StopMoveReleaseError) as raised:
        case.release()
    assert not isinstance(raised.value, ReleaseRefusedError)
    assert case.rows() == []


@pytest.mark.parametrize("role", ["tia_exec", "tia_control", "tia_ops"])
def test_no_role_writes_the_table_directly(db: PgTestDatabase, case: Case, role: str) -> None:
    case.release()
    for sql in (
        "INSERT INTO tia.stop_move_releases SELECT * FROM tia.stop_move_releases",
        "UPDATE tia.stop_move_releases SET position_ticket = 1",
        "DELETE FROM tia.stop_move_releases",
        "TRUNCATE tia.stop_move_releases",
    ):
        with pytest.raises(DBAPIError), db.as_role(role).begin() as connection:
            connection.execute(text(sql))


@pytest.mark.parametrize(
    "sql", ["UPDATE tia.stop_move_releases SET position_ticket = 1", "DELETE FROM tia.stop_move_releases"]
)
def test_even_the_administrator_changes_no_row(db: PgTestDatabase, case: Case, sql: str) -> None:
    case.release()
    with pytest.raises(DBAPIError), db.engine.begin() as admin:
        admin.execute(text(sql))
