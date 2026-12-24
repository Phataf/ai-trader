"""Portée du service XM en développement sur une vraie base : ce que chaque rôle lit d'elle (ADR 0058, § 3).

Les deux rôles du service lisent le nom et le type de leur base. Une base de type OPERATIONAL refuse, même jetable.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal

import pytest

from tests.fake_broker_support import START
from tests.pg_support import PgTestDatabase
from tests.simulation_support import SESSION, session_account
from traderia.control.xm_development import XmDevelopmentError
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.account_reads import AccountReads
from traderia.mt5.fake_broker import FakeAccount, FakeBroker
from traderia.runtime.xm_scope import XmGround, open_development, read_database
from traderia.storage.db.disposable import DisposableFacts, read_disposable_facts

pytestmark = pytest.mark.integration

ACCOUNT = session_account()
ROLES = ("tia_control", "tia_exec")


@pytest.fixture(scope="module")
def operational(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.OPERATIONAL) as database:
        yield database


def ground(database: PgTestDatabase) -> XmGround:
    broker = FakeBroker(
        clock=FixedClock(START),
        account=FakeAccount(login=ACCOUNT.login, server=ACCOUNT.server, balance=Decimal(100)),
        symbols=(),
    )
    return open_development(
        orders=broker,
        reads=AccountReads(broker, account=ACCOUNT, session_epoch=lambda: 1),
        control=read_database(database.as_role("tia_control")),
        execution=read_database(database.as_role("tia_exec")),
        account=ACCOUNT,
    )


@pytest.mark.parametrize("role", ROLES)
def test_each_role_reads_the_name_and_the_kind(pg_db: PgTestDatabase, role: str) -> None:
    assert read_disposable_facts(pg_db.as_role(role)) == DisposableFacts(
        database=pg_db.name, role=role, kind=EnvironmentKind.SIMULATION
    )


def test_a_test_database_opens_the_scope(pg_db: PgTestDatabase) -> None:
    assert ground(pg_db).scope.account_ref == SESSION


def test_an_operational_database_refuses_even_when_disposable(operational: PgTestDatabase) -> None:
    with pytest.raises(XmDevelopmentError, match="SIMULATION"):
        ground(operational)


def test_the_administrator_is_not_a_service_role(pg_db: PgTestDatabase) -> None:
    broker = FakeBroker(
        clock=FixedClock(START),
        account=FakeAccount(login=ACCOUNT.login, server=ACCOUNT.server, balance=Decimal(100)),
        symbols=(),
    )
    with pytest.raises(XmDevelopmentError, match="rôle"):
        open_development(
            orders=broker,
            reads=AccountReads(broker, account=ACCOUNT, session_epoch=lambda: 1),
            control=read_database(pg_db.engine),
            execution=read_database(pg_db.engine),
            account=ACCOUNT,
        )
