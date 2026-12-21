"""Émission des sorties protectrices sur PostgreSQL. La commande de gestion s'écrit dans ``tia.commands`` et
``tia.management_commands`` par ``tia_control``, dans une seule transaction, avant tout envoi. L'audit de l'émission
vit dans le flux d'audit du schéma courant. Un refus n'écrit aucune commande. Chaque essai est une commande nouvelle.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import text

from tests.integration.test_pg_issuance import AT, AUDIT_STREAM, audit_log
from tests.pg_support import PgTestDatabase
from tests.unit.test_control_commands import BINDING, RING, SETTINGS
from tests.unit.test_control_exit_issuance import ADMITTED, NotedBook, held, request, resting, spec
from traderia.control.exit_issuance import ExitIssuer, ExitRefusedError, ExitRequest
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import ManagementAction, ManagementReason
from traderia.storage.audit import verify_audit
from traderia.storage.db.records import ContractStore
from traderia.storage.db.streams import PgChainedStream

pytestmark = pytest.mark.integration

R = ManagementReason
A = ManagementAction


def issue(pg_db: PgTestDatabase, the_request: ExitRequest, **readings: Any) -> ManagementCommand:
    the_issuer = ExitIssuer(
        pg_db.as_role("tia_control"),
        audit=audit_log(pg_db),
        book=NotedBook([]),
        keyring=RING,
        binding=BINDING,
        settings=SETTINGS,
    )
    return the_issuer.issue(
        the_request,
        positions=readings.get("positions", (held(),)),
        orders=readings.get("orders", (resting(),)),
        spec=readings.get("spec", spec()),
        now=AT,
    )


COUNTS = (text("SELECT count(*) FROM tia.commands"), text("SELECT count(*) FROM tia.management_commands"))


def command_rows(pg_db: PgTestDatabase) -> tuple[int, ...]:
    """Lignes des registres de commandes ; la base étant partagée, les tests comparent un avant et un après."""
    with pg_db.engine.connect() as connection:
        return tuple(connection.execute(count).scalar_one() for count in COUNTS)


@pytest.mark.parametrize(("reason", "action"), ADMITTED)
def test_an_exit_command_is_stored_by_control_and_verifies(
    pg_db: PgTestDatabase, reason: ManagementReason, action: ManagementAction
) -> None:
    command = issue(pg_db, request(reason, action))
    assert ContractStore(pg_db.as_role("tia_control")).get(ManagementCommand, command_id=command.command_id) == command
    RING.verify(command)
    with pg_db.engine.connect() as connection:
        kind = connection.execute(
            text("SELECT kind FROM tia.commands WHERE command_id = :command_id"), {"command_id": command.command_id}
        ).scalar_one()
    assert kind == "management"


def test_an_issued_exit_is_audited_on_the_current_schema(pg_db: PgTestDatabase) -> None:
    command = issue(pg_db, request(R.HOLDING_RULE, A.CLOSE))
    subject = str(command.command_id)
    events = [(e.action, e.payload["reason"]) for e in audit_log(pg_db).events() if e.subject_id == subject]
    assert events == [("management_command.issued", "HOLDING_RULE")]
    assert verify_audit(PgChainedStream(pg_db.as_role("tia_control"), "audit_events", AUDIT_STREAM)).events >= 1


def test_a_refused_exit_writes_no_command(pg_db: PgTestDatabase) -> None:
    before = command_rows(pg_db)
    with pytest.raises(ExitRefusedError):
        issue(pg_db, request(R.HOLDING_RULE, A.CLOSE), positions=())
    assert command_rows(pg_db) == before


def test_each_attempt_is_a_new_command(pg_db: PgTestDatabase) -> None:
    before = command_rows(pg_db)
    first = issue(pg_db, request(R.MISSING_STOP, A.CLOSE))
    second = issue(pg_db, request(R.MISSING_STOP, A.CLOSE))
    assert first.command_id != second.command_id
    assert command_rows(pg_db) == tuple(count + 2 for count in before)
