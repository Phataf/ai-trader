"""Le numéro d'ordre du courtier et les entrées signées sur PostgreSQL (ADR 0048, amendement 2, partie A) : ce que seule
la base prouve. Bases jetables, données fictives.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.integration.pg_command_journal_support import AT, lease, moved_stop, ordered
from tests.pg_support import PgTestDatabase
from traderia.core.contracts import ExecutionReport, OrderCommand
from traderia.core.contracts.enums import CommandStatus, DataOrigin
from traderia.core.ids import uuid7
from traderia.core.ports import BrokerTradeResult, FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.outcome_reports import OutcomeReports
from traderia.storage.db.signed_entries import PgOutcomeReportStore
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


def written(db: PgTestDatabase, command: OrderCommand, order: int, *, role: str = "tia_exec") -> None:
    report = ExecutionReport(
        report_id=uuid7(),
        command_id=command.command_id,
        reported_at=AT,
        account_ref=command.account_ref,
        mode=command.mode,
        status=S.SENT,
        order_ticket=order,
        data_origin=DataOrigin.SIMULATED,
    )
    PgOutcomeReportStore(db.as_role(role)).put(report)


def entries(db: PgTestDatabase, account: str) -> dict[uuid.UUID, Any]:
    found = PgStopMoveReleases(lease(db, account)).entries()
    assert len({entry.command_id for entry in found}) == len(found)
    return {entry.command_id: entry for entry in found}


def test_every_signed_entry_is_read_with_the_numbers_of_the_broker(db: PgTestDatabase, account: str) -> None:
    known, twice, lost = (ordered(db, account) for _ in range(3))
    moved_stop(db, account)  # une commande de gestion n'est pas une entrée
    written(db, known, 11)
    written(db, twice, 12)
    written(db, twice, 12)
    written(db, twice, 13)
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
    written(db, ordered(db, f"{account}-b"), 11)
    assert entries(db, account) == {}


def test_the_report_of_an_outcome_keeps_its_number(db: PgTestDatabase, account: str) -> None:
    command = ordered(db, account)
    reports = OutcomeReports(
        PgOutcomeReportStore(db.as_role("tia_exec")), clock=FixedClock(AT), data_origin=DataOrigin.SIMULATED
    )
    reports.sent(command, S.SENT, BrokerTradeResult(retcode=10008, order_ticket=21))
    assert entries(db, account)[command.command_id].order_tickets == {21}


def test_only_the_connector_writes_a_number(db: PgTestDatabase, account: str) -> None:
    command = ordered(db, account)
    with pytest.raises(DBAPIError, match="permission denied"):
        written(db, command, 11, role="tia_control")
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
