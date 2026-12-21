"""Lectures des positions transmises au carnet des sorties, sur le journal PostgreSQL (PR-A2, ADR 0044).

Ce que la base doit prouver, et que le double en mémoire ne peut pas : une sortie décidée avant un redémarrage du
processus reste due après la relecture du journal et la première lecture complète des positions, et ne se termine que
sur deux lectures sans sa position, à 10 s au moins ; la fin n'est écrite qu'une fois, même si une lecture la retrouve.

Données synthétiques, bases jetables (CI). Un résultat prouve le SQL sur PostgreSQL 16, rien de plus.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.factories import NOW
from tests.pg_support import PgTestDatabase
from tests.unit.test_control_positions_snapshot_read import Mono, Reader, position
from traderia.control.exit_book import ExitDone
from traderia.control.exit_store_pg import PgExitDutyStore
from traderia.control_service.exit_recovery import ExitRecovery, RecoveryPhase
from traderia.core.contracts.enums import ManagementReason
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.runtime.exits import ExitPositionsFeed

pytestmark = pytest.mark.integration

A = "xm-demo-a"
HELD = 7


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


def process(db: PgTestDatabase, clock: FixedClock) -> ExitRecovery:
    """Un processus neuf : un carnet relu depuis le journal en base."""
    recovery = ExitRecovery(PgExitDutyStore(db.as_role("tia_control")), clock, accounts=frozenset({A}))
    assert recovery.rebuild()
    return recovery


def test_an_exit_decided_before_a_restart_is_due_again_and_ends_on_two_reads(db: PgTestDatabase) -> None:
    clock, mono = FixedClock(NOW), Mono(1000.0)
    reader = Reader(position(HELD))
    first = process(db, clock)
    ExitPositionsFeed(recovery=first, reader=reader, account_ref=A, clock=clock, monotonic=mono).read()
    first.exit_decided(A, HELD, ManagementReason.MISSING_STOP)
    assert first.exits_due(A, as_of=clock.now()) is not None

    clock.advance(5)
    again = process(db, clock)  # redémarrage : rien n'est gardé en mémoire
    feed = ExitPositionsFeed(recovery=again, reader=reader, account_ref=A, clock=clock, monotonic=mono)
    assert again.exits_due(A, as_of=clock.now()) is None  # aucune lecture complète depuis le redémarrage
    assert feed.read() is True
    assert again.phase(A) is RecoveryPhase.OPEN
    due = again.exits_due(A, as_of=clock.now())
    assert due is not None and due.position_tickets == (HELD,)

    reader.answer = ()  # le courtier a fermé la position
    clock.advance(1)
    mono.value += 1
    assert feed.read() is True
    due = again.exits_due(A, as_of=clock.now())
    assert due is not None and due.position_tickets == (HELD,)
    clock.advance(10)
    mono.value += 10
    assert feed.read() is True
    clock.advance(1)
    mono.value += 1
    assert feed.read() is True  # une lecture de plus ne réécrit pas la fin
    due = again.exits_due(A, as_of=clock.now())
    assert due is not None and due.position_tickets == ()

    store = PgExitDutyStore(db.as_role("tia_exec"))
    assert sum(isinstance(e, ExitDone) for e in store.events()) == 1
