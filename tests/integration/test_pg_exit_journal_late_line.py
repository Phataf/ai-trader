"""Une ligne de trop au carnet des sorties, sur PostgreSQL : la base l'accepte, et la relecture s'en passe.

Les essais en mémoire supposent que la base accepte une ligne tardive ; seul PostgreSQL le prouve. Bases jetables de la
CI, données inventées.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text
from structlog.testing import capture_logs

from tests.factories import NOW
from tests.pg_support import PgTestDatabase
from traderia.control.exit_book import CommandIssued, ExitDone, ExitEvent, ExitOpened, ExitStoreError, ReasonAdded
from traderia.control.exit_store_pg import PgExitDutyStore
from traderia.control_service.exit_recovery import ExitRecovery
from traderia.core.contracts.enums import ManagementReason
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind

pytestmark = pytest.mark.integration

HERE, ELSEWHERE = "compte-a", "compte-b"
DUE, FINISHED = 8, 7
ENDED, LATE = NOW + timedelta(seconds=10), NOW + timedelta(seconds=60)


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


def store_of(db: PgTestDatabase) -> PgExitDutyStore:
    return PgExitDutyStore(db.as_role("tia_control"))


def opened(ticket: int, account: str = HERE) -> ExitOpened:
    return ExitOpened(account_ref=account, position_ticket=ticket, reason=ManagementReason.MISSING_STOP, at=NOW)


def done(ticket: int) -> ExitDone:
    return ExitDone(
        account_ref=HERE,
        position_ticket=ticket,
        positions_read_at=ENDED,
        first_reading_id=uuid4(),
        second_reading_id=uuid4(),
        at=ENDED,
    )


def reread(db: PgTestDatabase, account: str = HERE) -> ExitRecovery:
    return ExitRecovery(store_of(db), FixedClock(LATE), accounts=frozenset({account}))


def due(recovery: ExitRecovery, account: str = HERE) -> list[int]:
    assert recovery.book is not None
    return [duty.position_ticket for duty in recovery.book.open_duties(account)]


@pytest.mark.parametrize(
    "late",
    [
        pytest.param(
            CommandIssued(account_ref=HERE, position_ticket=FINISHED, command_id=uuid4(), expires_at=LATE, at=LATE),
            id="note",
        ),
        pytest.param(
            ReasonAdded(account_ref=HERE, position_ticket=FINISHED, reason=ManagementReason.HOLDING_RULE, at=LATE),
            id="raison",
        ),
        pytest.param(done(FINISHED), id="fin"),
    ],
)
def test_the_base_takes_a_late_line_and_the_next_program_reads_its_book(db: PgTestDatabase, late: ExitEvent) -> None:
    for event in (opened(DUE), opened(FINISHED), done(FINISHED)):
        store_of(db).append(event)
    assert store_of(db).append(late) == 4  # une autre connexion, comme celle d'un programme qui se réveille
    recovery = reread(db)
    with capture_logs() as logs:
        assert recovery.rebuild()
    assert due(recovery) == [DUE]
    assert [log["line"] for log in logs if log["event"] == "exit_journal_line_ignored"] == [4]


def test_a_line_of_another_account_this_version_cannot_read_holds_only_that_account(db: PgTestDatabase) -> None:
    store_of(db).append(opened(DUE))
    store_of(db).append(opened(FINISHED, ELSEWHERE))
    with db.engine.begin() as connection:  # comme l'écrirait une version plus récente
        connection.execute(text("SET LOCAL session_replication_role = replica"))
        connection.execute(
            text("UPDATE tia.exit_journal SET body = jsonb_set(body, '{reason}', '\"NEWER_REASON\"') WHERE seq = 2")
        )
    here = reread(db)
    assert here.rebuild() and due(here) == [DUE]
    assert not reread(db, ELSEWHERE).rebuild()
    with pytest.raises(ExitStoreError):
        store_of(db).events()
