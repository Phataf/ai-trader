"""Ouverture du registre d'un compte simulé neuf, sur PostgreSQL : une base jetable par test, rôle ``tia_control``.

Aucune migration : tables de la 0001. Le mandat signé et le compte sont fictifs ; seul le registre est réel.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from sqlalchemy import text

from tests.control_service_support import CALENDAR, LIMITS, A, D, World, signed, weekly
from tests.pg_support import PgTestDatabase
from traderia.control_service.register_opening import (
    Opening,
    OpeningRefusal,
    RegisterOpening,
    RegisterOpeningRefusedError,
)
from traderia.core.contracts import Mandate
from traderia.core.provenance import EnvironmentKind
from traderia.runtime.register import Register
from traderia.storage.db.register import PgRegisterStore

pytestmark = pytest.mark.integration


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child() as database:
        yield database


def opening(db: PgTestDatabase, mandate: Mandate | None = None) -> RegisterOpening:
    """Un nouvel objet à chaque appel, comme après un redémarrage : rien ne vient de la mémoire."""
    world = World() if mandate is None else World(mandate=mandate)
    world.over["command_owners"] = {}
    return RegisterOpening(
        environment=EnvironmentKind.SIMULATION,
        registers=Register(PgRegisterStore(db.as_role("tia_control"))),
        broker=world,
        control=world,
        clock=world.clock,
        calendar=CALENDAR,
        limits=LIMITS,
    )


def rows(db: PgTestDatabase) -> list[tuple[str, str, str]]:
    query = """
        SELECT 'entry', mandate_id, payload_sha256 FROM tia.ledger_entries
        UNION ALL SELECT 'state', mandate_id, payload_sha256 FROM tia.ledger_states ORDER BY 1, 2, 3
    """
    with db.engine.connect() as connection:
        return [(str(kind), str(mandate), str(sha)) for kind, mandate, sha in connection.execute(text(query))]


def test_a_new_account_has_no_register_then_one(db: PgTestDatabase) -> None:
    registers = Register(PgRegisterStore(db.as_role("tia_control")))
    assert registers.mandates(A) == frozenset()
    assert opening(db).open(A) is Opening.OPENED
    assert registers.mandates(A) == {"m1-demo"}
    assert [kind for kind, _, _ in rows(db)] == ["entry", "state"]


def test_opening_again_after_a_restart_writes_nothing(db: PgTestDatabase) -> None:
    opening(db).open(A)
    before = rows(db)
    assert opening(db).open(A) is Opening.ALREADY_OPEN
    assert rows(db) == before


@pytest.mark.parametrize(
    ("changed", "code"),
    [
        (
            signed(version=2, supersedes_version=1, cycle=weekly(capital_reference=D(200))),
            OpeningRefusal.CAPITAL_DIFFERS,
        ),
        (signed(mandate_id="m2-demo"), OpeningRefusal.OTHER_MANDATE),
    ],
    ids=["another-amount", "another-mandate"],
)
def test_another_amount_or_another_mandate_refuses_and_writes_nothing(
    db: PgTestDatabase, changed: Mandate, code: OpeningRefusal
) -> None:
    opening(db).open(A)
    before = rows(db)
    with pytest.raises(RegisterOpeningRefusedError) as raised:
        opening(db, changed).open(A)
    assert raised.value.code is code
    assert rows(db) == before
