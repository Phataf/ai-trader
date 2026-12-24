"""Le numéro d'ordre du courtier et les entrées signées sur PostgreSQL (ADR 0048, amendement 2, partie A) : ce que seule
la base prouve. Bases jetables, données fictives.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import DBAPIError

from tests.integration.pg_command_journal_support import (
    AT,
    Journal,
    age_heartbeat,
    journal,
    lease,
    moved_stop,
    ordered,
    written,
)
from tests.integration.test_pg_command_journal import terminate
from tests.pg_support import PgTestDatabase
from traderia.core.contracts import ExecutionReport, OrderCommand
from traderia.core.contracts.enums import CommandStatus, DataOrigin
from traderia.core.ids import uuid7
from traderia.core.ports import BrokerTradeResult, FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.outcome_reports import OutcomeReports
from traderia.storage.db.command_journal import CommandJournalError, CommandMoveRefusedError
from traderia.storage.db.records import ContractStore
from traderia.storage.db.stop_move_releases import PgStopMoveReleases, StopMoveReleaseError

pytestmark = pytest.mark.integration

S = CommandStatus


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def account() -> str:
    return f"sim-{uuid.uuid4().hex[:12]}"


def report(command: OrderCommand, order: int) -> ExecutionReport:
    return ExecutionReport(
        report_id=uuid7(),
        command_id=command.command_id,
        reported_at=AT,
        account_ref=command.account_ref,
        mode=command.mode,
        status=S.SENT,
        order_ticket=order,
        data_origin=DataOrigin.SIMULATED,
    )


def numbered(db: PgTestDatabase, command: OrderCommand, order: int, *, role: str = "tia_exec") -> None:
    ContractStore(db.as_role(role)).put(report(command, order))


def entries(db: PgTestDatabase, account: str) -> dict[uuid.UUID, Any]:
    found = PgStopMoveReleases(lease(db, account)).entries()
    assert len({entry.command_id for entry in found}) == len(found)
    return {entry.command_id: entry for entry in found}


def test_every_signed_entry_is_read_with_the_numbers_of_the_broker(db: PgTestDatabase, account: str) -> None:
    known, twice, lost = (ordered(db, account) for _ in range(3))
    moved_stop(db, account)  # une commande de gestion n'est pas une entrée
    numbered(db, known, 11)
    numbered(db, twice, 12)
    numbered(db, twice, 12)
    numbered(db, twice, 13)
    found = entries(db, account)
    assert {key: entry.order_tickets for key, entry in found.items()} == {
        known.command_id: frozenset({11}),
        twice.command_id: frozenset({12, 13}),
        lost.command_id: frozenset(),
    }
    entry = found[lost.command_id]
    assert (entry.symbol, entry.side) == (lost.symbol, lost.side)
    assert (entry.volume_lots, entry.stop_loss) == (lost.volume_lots, lost.stop_loss)


def test_another_account_is_never_read(db: PgTestDatabase, account: str) -> None:
    numbered(db, ordered(db, f"{account}-b"), 11)
    assert entries(db, account) == {}


# --- l'issue et le numéro, dans la même transaction -------------------------------------------------------------------


def sending(db: PgTestDatabase, account: str) -> tuple[Journal, OrderCommand]:
    """Une entrée partie, dont l'issue reste à écrire."""
    the_journal, command = journal(db, account), ordered(db, account)
    the_journal.through(command, S.SENDING)
    return the_journal, command


def numbers(db: PgTestDatabase, command: OrderCommand) -> list[int | None]:
    with db.engine.connect() as connection:
        found = connection.execute(
            text("SELECT order_ticket FROM tia.execution_reports WHERE command_id = :c"), {"c": command.command_id}
        )
        return list(found.scalars())


def outcome(db: PgTestDatabase, command: OrderCommand) -> tuple[list[tuple[int, str]], list[int | None]]:
    return written(db, command), numbers(db, command)


SENT_ONLY = [(1, "SENDING")]
SETTLED = [(1, "SENDING"), (2, "SENT")]


def test_the_outcome_and_the_number_are_written_together(db: PgTestDatabase, account: str) -> None:
    the_journal, command = sending(db, account)
    outcomes = OutcomeReports(the_journal, clock=FixedClock(AT), data_origin=DataOrigin.SIMULATED)
    found = outcomes.sent(command, S.SENT, "accepté", BrokerTradeResult(retcode=10008, order_ticket=21))
    assert found.report is not None
    outcomes.write(command, S.SENDING, found, found.report)
    assert outcome(db, command) == (SETTLED, [21])
    age_heartbeat(db, account)  # un processus neuf reprend le compte et relit le numéro
    assert entries(db, account)[command.command_id].order_tickets == {21}


class StoppedError(Exception):
    """Le programme s'arrête ici."""


@pytest.mark.parametrize("before", ["move_command", "INSERT INTO tia.execution_reports", "COMMIT"])
def test_a_stop_before_the_end_writes_neither(db: PgTestDatabase, account: str, before: str) -> None:
    """Arrêt avant l'issue, entre l'issue et le numéro, puis juste avant la validation."""
    the_journal, command = sending(db, account)
    engine = db.as_role("tia_exec")
    reached: list[str] = []

    def stop() -> None:
        reached.append(before)
        raise StoppedError

    def on_statement(_connection: Any, _cursor: Any, statement: str, *_: Any) -> None:
        if before in statement:
            stop()

    def on_commit(_connection: Any) -> None:
        if before == "COMMIT":
            stop()

    event.listen(engine, "before_cursor_execute", on_statement)
    event.listen(engine, "commit", on_commit)
    try:
        with pytest.raises(StoppedError):
            the_journal.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command, 22))
    finally:
        event.remove(engine, "before_cursor_execute", on_statement)
        event.remove(engine, "commit", on_commit)
    assert reached == [before]
    assert outcome(db, command) == (SENT_ONLY, [])


def test_a_lost_answer_writes_one_outcome_and_one_number(db: PgTestDatabase, account: str) -> None:
    """La base a tout écrit, sa réponse se perd : le rappel retrouve les deux lignes et n'en ajoute aucune."""
    the_journal, command = sending(db, account)
    engine = db.as_role("tia_exec")
    cuts: list[int] = []

    def cut_after_commit(connection: Any) -> None:
        if cuts:
            return
        driver = connection.connection.dbapi_connection
        cuts.append(driver.info.backend_pid)
        driver.commit()  # l'écriture a tenu…
        terminate(db, cuts[0])
        connection.execute(text("SELECT 1"))  # … et sa réponse se perd

    event.listen(engine, "commit", cut_after_commit)
    try:
        attached = the_journal.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command, 23))
    finally:
        event.remove(engine, "commit", cut_after_commit)
    assert (attached, len(cuts)) == (True, 1)
    assert outcome(db, command) == (SETTLED, [23])


def test_a_number_already_attached_to_another_entry_stays_with_it(db: PgTestDatabase, account: str) -> None:
    the_journal, command = sending(db, account)
    first = ordered(db, account)
    numbered(db, first, 24)
    numbered(db, ordered(db, f"{account}-b"), 25)  # un autre compte a ses propres numéros
    assert not the_journal.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(command, 24))
    assert (outcome(db, command), numbers(db, first)) == ((SETTLED, []), [24])
    later = ordered(db, account)
    the_journal.through(later, S.SENDING)
    assert the_journal.move_entry(later.command_id, S.SENDING, S.SENT, "accepté", report(later, 25))
    assert outcome(db, later) == (SETTLED, [25])


def test_a_second_number_for_the_same_entry_is_refused(db: PgTestDatabase, account: str) -> None:
    """Une ligne sans numéro ne contredit rien ; un autre numéro, si."""
    the_journal, command = sending(db, account)
    nameless = report(command, 29).model_copy(update={"report_id": uuid7(), "order_ticket": None})
    ContractStore(db.as_role("tia_exec")).put(nameless)
    assert the_journal.move_entry(command.command_id, S.SENDING, S.UNKNOWN, "incertain", report(command, 29))
    assert not the_journal.move_entry(command.command_id, S.UNKNOWN, S.SENT, "relu", report(command, 30))
    assert written(db, command) == [(1, "SENDING"), (2, "UNKNOWN"), (3, "SENT")]
    assert [number for number in numbers(db, command) if number] == [29]


def test_a_refused_outcome_writes_no_number(db: PgTestDatabase, account: str) -> None:
    the_journal, command = sending(db, account)
    with pytest.raises(CommandMoveRefusedError):
        the_journal.move_entry(command.command_id, S.UNKNOWN, S.SENT, "accepté", report(command, 26))
    assert outcome(db, command) == (SENT_ONLY, [])


def test_a_refused_number_writes_no_outcome(db: PgTestDatabase, account: str) -> None:
    """La base refuse la ligne du numéro, ici pour son étiquette : l'issue n'est pas écrite seule."""
    the_journal, command = sending(db, account)
    foreign = report(command, 27).model_copy(update={"data_origin": DataOrigin.EXTERNAL_HISTORICAL})
    with pytest.raises(CommandJournalError):
        the_journal.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", foreign)
    assert outcome(db, command) == (SENT_ONLY, [])


def test_the_report_of_another_command_or_account_is_refused(db: PgTestDatabase, account: str) -> None:
    the_journal, command = sending(db, account)
    for other in (ordered(db, account), ordered(db, f"{account}-b")):
        with pytest.raises(ValueError, match="autre commande"):
            the_journal.move_entry(command.command_id, S.SENDING, S.SENT, "accepté", report(other, 28))
    assert outcome(db, command) == (SENT_ONLY, [])


def test_only_the_connector_writes_a_number(db: PgTestDatabase, account: str) -> None:
    command = ordered(db, account)
    with pytest.raises(DBAPIError, match="permission denied"):
        numbered(db, command, 11, role="tia_control")
    assert entries(db, account)[command.command_id].order_tickets == frozenset()


def test_an_altered_entry_makes_the_whole_list_unreadable(db: PgTestDatabase, account: str) -> None:
    ordered(db, account)
    altered = ordered(db, account)
    with db.engine.begin() as admin:
        admin.execute(text("SET LOCAL session_replication_role = replica"))
        admin.execute(
            text("UPDATE tia.order_commands SET payload = payload || ' ' WHERE command_id = :c"),
            {"c": altered.command_id},
        )
    with pytest.raises(StopMoveReleaseError):
        entries(db, account)
