"""Une fermeture suit sa position en base quand le courtier change son ticket (ADR 0048, amendement 2, partie A). CI.

- **Un ancien ticket retrouvé** : une première fermeture, signée sous un autre ticket, retient la seconde.
- **La paire et la commande** s'écrivent ensemble, ou pas du tout.
- **Deux demandes en même temps**, sous l'ancien et le nouveau ticket : une seule est signée.
- **Ticket jamais changé** : rien ne s'écrit dans ``tia.position_tickets``.

Un compte neuf par essai, une base jetable, un courtier inventé.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.integration.test_pg_issuance import AT, audit_log
from tests.pg_support import PgTestDatabase
from tests.unit.test_control_commands import BINDING, RING, SETTINGS
from tests.unit.test_control_exit_issuance import NotedBook, held, spec
from traderia.control.exit_issuance import ExitIssuer, ExitRefusal, ExitRefusedError, ExitRequest
from traderia.control.exits import CommandReading, ReadCommand
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import CommandStatus, ManagementAction, ManagementReason
from traderia.core.ports import BrokerPosition
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db.records import ContractStore, RecordIntegrityError

pytestmark = pytest.mark.integration

LATER = AT + timedelta(minutes=5)


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def account() -> str:
    return f"sim-{uuid.uuid4().hex[:12]}"


@pytest.fixture
def opened() -> BrokerPosition:
    """Une position ouverte par l'ordre du même numéro ; ses numéros ne servent à aucun autre essai."""
    number = uuid.uuid4().int % 10**9 + 1
    return replace(held(), ticket=number, identifier=number)


def under(position: BrokerPosition, shift: int) -> BrokerPosition:
    return replace(position, ticket=position.identifier + shift)


def unknown(_command_id: uuid.UUID) -> CommandReading:
    return CommandReading(status=CommandStatus.UNKNOWN, at=AT, reason="réponse perdue")


def failed(_command_id: uuid.UUID) -> CommandReading:
    return CommandReading(status=CommandStatus.FAILED, at=AT, reason="relue")


def ask(
    db: PgTestDatabase, account: str, position: BrokerPosition, *, at: Any = AT, read: ReadCommand = unknown
) -> ManagementCommand:
    issuer = ExitIssuer(
        db.as_role("tia_control"),
        audit=audit_log(db),
        book=NotedBook([]),
        read=read,
        keyring=RING,
        binding=replace(BINDING, account_ref=account),
        settings=SETTINGS,
    )
    return issuer.issue(
        ExitRequest(
            account_ref=account,
            reason=ManagementReason.HOLDING_RULE,
            action=ManagementAction.CLOSE,
            position_ticket=position.ticket,
        ),
        positions=(position,),
        orders=(),
        spec=spec(),
        positions_as_of=at,
        now=at,
    )


def tickets(db: PgTestDatabase, account: str) -> list[tuple[Any, ...]]:
    with db.engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT position_ticket, position_identifier, data_origin FROM tia.position_tickets "
                "WHERE account_ref = :a ORDER BY recorded_at, position_ticket"
            ),
            {"a": account},
        ).all()
    return [tuple(row) for row in rows]


def signed(db: PgTestDatabase, account: str) -> int:
    with db.engine.connect() as connection:
        return int(
            connection.execute(
                text("SELECT count(*) FROM tia.management_commands WHERE account_ref = :a"), {"a": account}
            ).scalar_one()
        )


def test_a_ticket_that_never_changes_writes_nothing(db: PgTestDatabase, account: str, opened: BrokerPosition) -> None:
    ask(db, account, opened)
    assert (signed(db, account), tickets(db, account)) == (1, [])


@pytest.mark.parametrize("shifts", [(0, 1), (1, 2), (0, 1, 2)], ids=["premier", "deux-fois", "trois-tickets"])
def test_a_close_signed_under_another_ticket_holds_the_next_one(
    db: PgTestDatabase, account: str, opened: BrokerPosition, shifts: tuple[int, ...]
) -> None:
    first, *others = shifts
    ask(db, account, under(opened, first))
    for shift in others:
        with pytest.raises(ExitRefusedError) as refused:
            ask(db, account, under(opened, shift), at=LATER)
        assert refused.value.code is ExitRefusal.PREVIOUS_UNSETTLED
    assert signed(db, account) == 1


def test_once_settled_the_next_close_aims_at_the_new_ticket(
    db: PgTestDatabase, account: str, opened: BrokerPosition
) -> None:
    ask(db, account, under(opened, 1))
    second = ask(db, account, under(opened, 2), at=LATER, read=failed)
    assert second.position_ticket == opened.identifier + 2
    pairs = [(opened.identifier + shift, opened.identifier, "SIMULATED") for shift in (1, 2)]
    assert (signed(db, account), tickets(db, account)) == (2, pairs)


def test_a_refused_close_writes_no_pair(db: PgTestDatabase, account: str, opened: BrokerPosition) -> None:
    ask(db, account, opened)
    with pytest.raises(ExitRefusedError):
        ask(db, account, under(opened, 1), at=LATER)
    assert (signed(db, account), tickets(db, account)) == (1, [])


def test_two_requests_at_once_under_two_tickets_sign_one_close(
    db: PgTestDatabase, account: str, opened: BrokerPosition
) -> None:
    gate, outcomes = threading.Barrier(2), list[str]()

    def go(position: BrokerPosition) -> None:
        gate.wait(30)
        try:
            ask(db, account, position)
            outcomes.append("signée")
        except ExitRefusedError as refused:
            outcomes.append(refused.code.value)

    threads = [threading.Thread(target=go, args=(under(opened, shift),)) for shift in (0, 1)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert sorted(outcomes) == sorted(["signée", ExitRefusal.PREVIOUS_UNSETTLED.value])
    assert signed(db, account) == 1


def test_another_position_or_account_is_never_held(db: PgTestDatabase, account: str, opened: BrokerPosition) -> None:
    ask(db, account, under(opened, 1))
    ask(db, account, replace(opened, ticket=opened.ticket + 10, identifier=opened.ticket + 10))
    ask(db, f"{account}-b", under(opened, 2))
    assert (signed(db, account), signed(db, f"{account}-b")) == (2, 1)


def test_a_ticket_already_tied_to_another_position_is_refused(
    db: PgTestDatabase, account: str, opened: BrokerPosition
) -> None:
    ask(db, account, under(opened, 1))
    stolen = replace(opened, ticket=opened.ticket + 1, identifier=opened.ticket + 5)
    with pytest.raises(RecordIntegrityError):
        ask(db, account, stolen, at=LATER)
    assert signed(db, account) == 1


@pytest.mark.parametrize("role", ["tia_exec", "tia_ui", "tia_ops", "tia_strategy"])
def test_no_other_role_reads_or_writes_the_table(db: PgTestDatabase, account: str, role: str) -> None:
    insert = "INSERT INTO tia.position_tickets (account_ref, position_ticket, position_identifier) VALUES (:a, 2, 1)"
    for sql in ("SELECT 1 FROM tia.position_tickets WHERE account_ref = :a", insert):
        with pytest.raises(DBAPIError) as refused, db.as_role(role).begin() as connection:
            connection.execute(text(sql), {"a": account})
        assert getattr(refused.value.orig, "sqlstate", None) == "42501"


def test_the_signer_only_adds_and_the_base_writes_the_origin(db: PgTestDatabase, account: str) -> None:
    store = ContractStore(db.as_role("tia_control"))
    with db.as_role("tia_control").begin() as connection:
        assert store.position_tickets(account, 1, 2, connection=connection) == {2}
        assert store.position_tickets(account, 1, 3, connection=connection) == {2, 3}
        assert store.position_tickets(account, 1, 3, connection=connection) == {2, 3}  # la même paire : rien de plus
    assert tickets(db, account) == [(2, 1, "SIMULATED"), (3, 1, "SIMULATED")]
    for sql in (
        "UPDATE tia.position_tickets SET position_identifier = 9",
        "DELETE FROM tia.position_tickets",
        "TRUNCATE tia.position_tickets",
    ):
        for engine in (db.as_role("tia_control"), db.engine):
            with pytest.raises(DBAPIError), engine.begin() as connection:
                connection.execute(text(sql))
