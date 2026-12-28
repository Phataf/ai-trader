"""Les annulations d'ordres signées se relisent en base, après un redémarrage (ADR 0058, § 8 et 10). CI.

Un compte neuf par essai, une base jetable, un courtier inventé.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta

import pytest
from sqlalchemy import text

from tests.integration.test_pg_issuance import AT, audit_log
from tests.pg_support import PgTestDatabase
from tests.unit.test_control_commands import BINDING, RING, SETTINGS
from tests.unit.test_control_exit_issuance import NotedBook, held, resting, spec
from traderia.control.exit_issuance import ExitIssuer, ExitRequest
from traderia.core.contracts import ManagementCommand
from traderia.core.contracts.enums import ManagementAction, ManagementReason
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db.records import ContractStore, RecordIntegrityError

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def account() -> str:
    return f"sim-{uuid.uuid4().hex[:12]}"


def ask(db: PgTestDatabase, account: str, *, order: int | None, at: datetime = AT) -> ManagementCommand:
    """Une annulation de cet ordre ; ``None`` : la fermeture d'une position."""
    issuer = ExitIssuer(
        db.as_role("tia_control"),
        audit=audit_log(db),
        book=NotedBook([]),
        read=lambda _command_id: None,
        keyring=RING,
        binding=replace(BINDING, account_ref=account),
        settings=SETTINGS,
    )
    closing = order is None
    return issuer.issue(
        ExitRequest(
            account_ref=account,
            reason=ManagementReason.HOLDING_RULE if closing else ManagementReason.PENDING_EXPIRY,
            action=ManagementAction.CLOSE if closing else ManagementAction.CANCEL_PENDING,
            position_ticket=held().ticket if closing else None,
            order_ticket=order,
        ),
        positions=(held(),),
        orders=() if order is None else (replace(resting(), ticket=order),),
        spec=spec(),
        positions_as_of=at,
        now=at,
    )


def store(db: PgTestDatabase, role: str = "tia_control") -> ContractStore:
    return ContractStore(db.as_role(role))


def test_only_the_cancellations_of_this_account_are_read_in_order(db: PgTestDatabase, account: str) -> None:
    later = ask(db, account, order=11, at=AT + timedelta(minutes=5))
    first = ask(db, account, order=12)
    ask(db, account, order=None)
    ask(db, f"{account}-b", order=11)
    assert store(db).cancellations(account) == (first, later)


def test_an_account_without_any_reads_an_empty_list(db: PgTestDatabase, account: str) -> None:
    ask(db, account, order=None)
    assert store(db).cancellations(account) == ()


def test_the_connector_reads_them_too(db: PgTestDatabase, account: str) -> None:
    """Un seul programme par compte en démo : il lit par l'un ou l'autre rôle."""
    signed = ask(db, account, order=11)
    assert store(db, "tia_exec").cancellations(account) == (signed,)


def test_a_changed_content_is_refused_never_read_as_absent(db: PgTestDatabase, account: str) -> None:
    signed = ask(db, account, order=11)
    forged = {**json.loads(signed.model_dump_json()), "order_ticket": 12}
    with db.engine.begin() as connection:
        connection.execute(text("ALTER TABLE tia.management_commands DISABLE TRIGGER USER"))
        connection.execute(
            text("UPDATE tia.management_commands SET payload = :p WHERE command_id = :c"),
            {"p": json.dumps(forged), "c": signed.command_id},
        )
        connection.execute(text("ALTER TABLE tia.management_commands ENABLE TRIGGER USER"))
    with pytest.raises(RecordIntegrityError):
        store(db).cancellations(account)
