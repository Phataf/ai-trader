"""Émission des sorties protectrices sur PostgreSQL. La commande de gestion s'écrit dans ``tia.commands`` et
``tia.management_commands`` par ``tia_control``, dans une seule transaction, avant tout envoi. L'audit de l'émission
vit dans le flux d'audit du schéma courant. Un refus n'écrit aucune commande. Une fermeture déjà signée pour un ticket
se relit en base : aucune seconde ne s'écrit tant que son issue n'est pas connue, même entre deux connexions.
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import text

from tests.integration.test_pg_issuance import AT, AUDIT_STREAM, audit_log
from tests.pg_support import PgTestDatabase
from tests.unit.test_control_commands import BINDING, RING, SETTINGS
from tests.unit.test_control_exit_issuance import ADMITTED, NotedBook, held, request, resting, spec
from traderia.control.exit_issuance import ExitIssuer, ExitRefusal, ExitRefusedError, ExitRequest
from traderia.control.exits import CommandReading, ReadCommand
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus, ManagementAction, ManagementReason
from traderia.core.ids import uuid7
from traderia.storage.audit import verify_audit
from traderia.storage.db.records import ContractStore
from traderia.storage.db.streams import PgChainedStream

pytestmark = pytest.mark.integration

R = ManagementReason
A = ManagementAction


@pytest.fixture
def ticket() -> int:
    """Un ticket par test : la base est partagée, et une fermeture sans issue retient la suivante du même ticket."""
    return uuid7().int % (1 << 40) + 1_000


def close(ticket: int, action: ManagementAction = A.CLOSE) -> ExitRequest:
    return request(R.RISK_ENGINE, action, position_ticket=ticket)


def issue(
    pg_db: PgTestDatabase, the_request: ExitRequest, *, read: ReadCommand = lambda _: None, **readings: Any
) -> ManagementCommand:
    the_issuer = ExitIssuer(
        pg_db.as_role("tia_control"),
        audit=audit_log(pg_db),
        book=NotedBook([]),
        read=read,
        keyring=RING,
        binding=BINDING,
        settings=SETTINGS,
    )
    return the_issuer.issue(
        the_request,
        positions=readings.get("positions", (held(ticket=the_request.position_ticket or 501),)),
        orders=readings.get("orders", (resting(),)),
        spec=readings.get("spec", spec()),
        positions_as_of=readings.get("now", AT),
        now=readings.get("now", AT),
    )


COUNTS = (text("SELECT count(*) FROM tia.commands"), text("SELECT count(*) FROM tia.management_commands"))


def command_rows(pg_db: PgTestDatabase) -> tuple[int, ...]:
    """Lignes des registres de commandes ; la base étant partagée, les tests comparent un avant et un après."""
    with pg_db.engine.connect() as connection:
        return tuple(connection.execute(count).scalar_one() for count in COUNTS)


@pytest.mark.parametrize(("reason", "action"), ADMITTED)
def test_an_exit_command_is_stored_by_control_and_verifies(
    pg_db: PgTestDatabase, ticket: int, reason: ManagementReason, action: ManagementAction
) -> None:
    over = {} if action is A.CANCEL_PENDING else {"position_ticket": ticket}
    command = issue(pg_db, request(reason, action, **over))
    assert ContractStore(pg_db.as_role("tia_control")).get(ManagementCommand, command_id=command.command_id) == command
    RING.verify(command)
    with pg_db.engine.connect() as connection:
        kind = connection.execute(
            text("SELECT kind FROM tia.commands WHERE command_id = :command_id"), {"command_id": command.command_id}
        ).scalar_one()
    assert kind == "management"


def test_an_issued_exit_is_audited_on_the_current_schema(pg_db: PgTestDatabase, ticket: int) -> None:
    command = issue(pg_db, request(R.HOLDING_RULE, A.CLOSE, position_ticket=ticket))
    subject = str(command.command_id)
    events = [(e.action, e.payload["reason"]) for e in audit_log(pg_db).events() if e.subject_id == subject]
    assert events == [("management_command.issued", "HOLDING_RULE")]
    assert verify_audit(PgChainedStream(pg_db.as_role("tia_control"), "audit_events", AUDIT_STREAM)).events >= 1


def test_a_refused_exit_writes_no_command(pg_db: PgTestDatabase) -> None:
    before = command_rows(pg_db)
    with pytest.raises(ExitRefusedError):
        issue(pg_db, request(R.HOLDING_RULE, A.CLOSE), positions=())
    assert command_rows(pg_db) == before


LATER = AT + timedelta(minutes=2)


def reading(status: CommandStatus, at: datetime = AT) -> ReadCommand:
    return lambda _: CommandReading(status=status, at=at, reason="constat")


@pytest.mark.parametrize("status", [CommandStatus.SENDING, CommandStatus.SENT, CommandStatus.UNKNOWN])
@pytest.mark.parametrize("second", [A.CLOSE, A.PARTIAL_CLOSE])
def test_a_second_close_waits_for_the_outcome_of_the_first_across_restarts(
    pg_db: PgTestDatabase, ticket: int, status: CommandStatus, second: ManagementAction
) -> None:
    """Chaque appel bâtit un émetteur neuf, sans mémoire : seule la base sait qu'une fermeture est déjà signée."""
    issue(pg_db, close(ticket))
    before = command_rows(pg_db)
    with pytest.raises(ExitRefusedError) as refused:
        issue(pg_db, close(ticket, second), read=reading(status), now=LATER)
    assert refused.value.code is ExitRefusal.PREVIOUS_UNSETTLED
    assert command_rows(pg_db) == before
    held_back = [e.payload for e in audit_log(pg_db).events() if e.payload.get("position_ticket") == ticket]
    assert [payload.get("code") for payload in held_back] == [None, "previous_unsettled"]


def test_a_close_that_did_nothing_is_replaced_by_a_new_command(pg_db: PgTestDatabase, ticket: int) -> None:
    before = command_rows(pg_db)
    first = issue(pg_db, close(ticket))
    second = issue(pg_db, close(ticket), read=reading(CommandStatus.REJECTED), now=LATER)
    assert first.command_id != second.command_id
    assert command_rows(pg_db) == tuple(count + 2 for count in before)


@pytest.mark.parametrize("unknown", ["first", "second"])
def test_every_close_read_back_must_be_settled(pg_db: PgTestDatabase, ticket: int, unknown: str) -> None:
    first = issue(pg_db, close(ticket))
    second = issue(pg_db, close(ticket), read=reading(CommandStatus.REJECTED), now=LATER)
    open_one = {"first": first, "second": second}[unknown].command_id

    def read(command_id: UUID) -> CommandReading:
        status = CommandStatus.UNKNOWN if command_id == open_one else CommandStatus.REJECTED
        return CommandReading(status=status, at=AT, reason="constat")

    with pytest.raises(ExitRefusedError) as refused:
        issue(pg_db, close(ticket), read=read, now=LATER + timedelta(minutes=2))
    assert refused.value.code is ExitRefusal.PREVIOUS_UNSETTLED


def test_every_close_of_the_ticket_is_read_back_whatever_their_number(pg_db: PgTestDatabase, ticket: int) -> None:
    """Huit essais sans effet, puis l'horloge recule : la fermeture sans issue porte la date la plus ancienne. Elle est
    relue quand même, et aucune seconde ne s'écrit."""
    unknown: list[UUID] = []

    def read(command_id: UUID) -> CommandReading:
        status = CommandStatus.UNKNOWN if command_id in unknown else CommandStatus.REJECTED
        return CommandReading(status=status, at=AT, reason="constat")

    for attempt in range(8):
        issue(pg_db, close(ticket), read=read, now=LATER + attempt * timedelta(minutes=2))
    unknown.append(issue(pg_db, close(ticket), read=read, now=AT + timedelta(seconds=90)).command_id)
    before = command_rows(pg_db)
    with pytest.raises(ExitRefusedError) as refused:
        issue(pg_db, close(ticket), read=read, now=LATER + timedelta(hours=1))
    assert refused.value.code is ExitRefusal.PREVIOUS_UNSETTLED
    assert command_rows(pg_db) == before


def test_the_close_of_another_ticket_or_a_cancel_holds_nothing(pg_db: PgTestDatabase, ticket: int) -> None:
    before = command_rows(pg_db)
    issue(pg_db, close(ticket))
    issue(pg_db, close(ticket + 1))
    issue(pg_db, request(R.PENDING_EXPIRY, A.CANCEL_PENDING))
    issue(pg_db, request(R.PENDING_EXPIRY, A.CANCEL_PENDING))
    assert command_rows(pg_db) == tuple(count + 4 for count in before)


def test_two_issuers_at_once_write_one_close(pg_db: PgTestDatabase, ticket: int) -> None:
    """Deux connexions demandent la même fermeture au même instant : le verrou par ticket en laisse signer une seule."""
    before = command_rows(pg_db)
    gate = threading.Barrier(2)
    outcomes: list[object] = []

    def ask() -> None:
        gate.wait(timeout=10)
        try:
            outcomes.append(issue(pg_db, close(ticket)).command_id)
        except ExitRefusedError as refused:
            outcomes.append(refused.code)

    workers = [threading.Thread(target=ask) for _ in range(2)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=30)
    assert len(outcomes) == 2
    assert outcomes.count(ExitRefusal.PREVIOUS_UNSETTLED) == 1
    assert command_rows(pg_db) == tuple(count + 1 for count in before)
