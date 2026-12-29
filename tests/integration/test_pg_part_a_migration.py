"""Montée et descente de la migration 0022 : levées d'un déplacement de stop et tickets successifs (ADR 0048).

- **Montée** sur une base qui a déjà un déplacement de stop sans issue : rien ne se lève seul, l'entrée attend encore.
- **Descente** à vide : le corps et les droits de ``tia.move_command`` reviennent, à l'identique.
- **Descente refusée** dès qu'une ligne existe dans l'une des deux tables : la base reste à la même révision.

Bases jetables, une par essai ; données inventées.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from tests.integration.pg_command_journal_support import AT, journal, lease, moved_stop, ordered, refused_send
from tests.pg_support import PgTestDatabase
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ids import uuid7
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.attested_positions import AttestedPositions
from traderia.storage.db import migrate
from traderia.storage.db import roles as r
from traderia.storage.db.command_journal import MoveRefusal
from traderia.storage.db.records import ContractStore
from traderia.storage.db.stop_move_releases import PgStopMoveReleases

pytestmark = pytest.mark.integration

S = CommandStatus
PREVIOUS, REVISION = "0021", "0022"
ACCOUNT = "sim-montee"
TICKET = 555
TABLES = (r.STOP_MOVE_RELEASES_TABLE, r.POSITION_TICKETS_TABLE)


def move_command(engine: Engine) -> tuple[str, str]:
    """Le corps de la fonction, et ses droits."""
    with engine.connect() as connection:
        [(body, rights)] = connection.execute(
            text("SELECT pg_get_functiondef(p.oid), p.proacl::text FROM pg_proc p WHERE p.proname = 'move_command'")
        ).all()
    return str(body), str(rights)


def present(engine: Engine) -> set[str]:
    with engine.connect() as connection:
        return {
            table
            for table in TABLES
            if connection.execute(text("SELECT to_regclass(:t)"), {"t": f"tia.{table}"}).scalar_one() is not None
        }


def seen(start: int) -> AttestedPositions:
    """Lecture sans aucune position, commencée ``start`` secondes après l'issue inconnue."""
    at = AT + timedelta(seconds=start)
    return AttestedPositions(
        account_ref=ACCOUNT,
        reading_id=uuid7(),
        started_at=at,
        ended_at=at,
        started=start,
        ended=start,
        session_epoch=1,
        lease_generation=1,
        positions=(),
    )


def released(db: PgTestDatabase) -> None:
    """Un déplacement de stop sans issue, puis levé."""
    held = lease(db, ACCOUNT)
    moved = moved_stop(db, ACCOUNT)
    journal(db, ACCOUNT, held=held).through(moved, S.SENDING, S.UNKNOWN)
    PgStopMoveReleases(held).release(moved.command_id, TICKET, first=seen(1), second=seen(11))


def ticketed(db: PgTestDatabase) -> None:
    """Une position dont le ticket a changé."""
    engine = db.as_role("tia_control")
    with engine.begin() as connection:
        ContractStore(engine).position_tickets(ACCOUNT, 1, 2, connection=connection)


def test_an_empty_base_goes_down_and_up_again(pg_db: PgTestDatabase) -> None:
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, PREVIOUS, environment_kind=EnvironmentKind.SIMULATION)
        before = move_command(engine)
        assert present(engine) == set()
        migrate.upgrade(engine, REVISION)
        after = move_command(engine)
        assert present(engine) == set(TABLES)
        assert (after[0] != before[0], after[1]) == (True, before[1])  # une condition change, aucun droit
        migrate.downgrade(engine, PREVIOUS)
        assert (move_command(engine), present(engine)) == (before, set())
        migrate.upgrade(engine, REVISION)
        assert (move_command(engine), present(engine)) == (after, set(TABLES))


def test_a_stop_move_already_without_an_outcome_is_released_only_on_purpose(pg_db: PgTestDatabase) -> None:
    """La montée ne lève rien : l'entrée attend encore, puis part après une levée écrite."""
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        migrate.downgrade(database.engine, PREVIOUS)
        held = lease(database, ACCOUNT)
        the_journal = journal(database, ACCOUNT, held=held)
        moved, entry = moved_stop(database, ACCOUNT), ordered(database, ACCOUNT)
        the_journal.through(moved, S.SENDING, S.UNKNOWN)
        assert refused_send(the_journal, entry) is MoveRefusal.JOURNAL_UNCERTAIN
        migrate.upgrade(database.engine, REVISION)
        assert refused_send(the_journal, entry) is MoveRefusal.JOURNAL_UNCERTAIN
        PgStopMoveReleases(held).release(moved.command_id, TICKET, first=seen(1), second=seen(11))
        the_journal.through(entry, S.SENDING)
        assert (the_journal.status(entry.command_id), the_journal.status(moved.command_id)) == (S.SENDING, S.UNKNOWN)


@pytest.mark.parametrize("write", [released, ticketed], ids=["levee", "ticket"])
def test_a_written_line_forbids_the_way_down(pg_db: PgTestDatabase, write: Callable[[PgTestDatabase], None]) -> None:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        write(database)
        before = move_command(database.engine)
        with pytest.raises(DBAPIError, match="descente refusée"):
            migrate.downgrade(database.engine, PREVIOUS)
        assert migrate.current_revision(database.engine) == migrate.head_revision()  # rien n'est descendu
        assert (move_command(database.engine), present(database.engine)) == (before, set(TABLES))
