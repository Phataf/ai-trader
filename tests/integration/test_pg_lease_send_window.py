"""Un détenteur figé puis réveillé n'envoie rien après une reprise du bail (risque A, lot A4). PostgreSQL : CI
seulement.

A prend le bail et bat ; il se fige plus de 30 s (battement vieilli en base, horloge monotone avancée) ; B reprend
(génération + 1). Au réveil, la base refuse le battement et la réservation de A (``lock_not_available``), ce qui efface
sa preuve ; et même sans ces refus, sa preuve locale a passé 20 s : l'appel préparé ne partirait pas.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from sqlalchemy import text

from tests.mt5_support import FakeTime
from tests.pg_support import PgTestDatabase
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.lease_window import lease_fresh
from traderia.storage.db.budget import (
    ConnectorLease,
    LeaseError,
    PgSharedBudget,
    SharedBudgetUnavailableError,
    sync_ceilings,
)

pytestmark = pytest.mark.integration

AT = datetime(2027, 3, 10, 9, 0, tzinfo=UTC)
SHA = "a" * 64
CEILINGS = {
    "system:HISTORY": (100, 60),
    "terminal:term-a:HISTORY": (100, 60),
    "account:xm-demo-a:HISTORY": (100, 60),
}
KEYS = {"system:HISTORY": 0, "terminal:term-a:HISTORY": 0, "account:xm-demo-a:HISTORY": 0}


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


def holder(db: PgTestDatabase, time: FakeTime) -> ConnectorLease:
    return ConnectorLease(db.as_role("tia_exec"), "term-a", "xm-demo-a", uuid.uuid4(), monotonic=time.monotonic)


def age_heartbeat(db: PgTestDatabase, seconds: int) -> None:
    with db.engine.begin() as connection:
        connection.execute(
            text(
                "UPDATE tia.connector_leases SET heartbeat_at = clock_timestamp() - make_interval(secs => :s) "
                "WHERE terminal_ref = 'term-a'"
            ),
            {"s": seconds},
        )


def test_a_frozen_holder_woken_after_a_takeover_cannot_send(db: PgTestDatabase) -> None:
    sync_ceilings(db.as_role("tia_ops"), CEILINGS, config_sha256=SHA)
    time_a, time_b = FakeTime(), FakeTime()
    a, b = holder(db, time_a), holder(db, time_b)
    assert a.acquire() == 1
    a.heartbeat()
    assert lease_fresh(a, time_a.monotonic())
    time_a.sleep(31)  # A figé
    age_heartbeat(db, 31)
    assert b.acquire() == 2  # reprise
    assert lease_fresh(a, time_a.monotonic()) is False  # la fenêtre locale est déjà fermée
    with pytest.raises(SharedBudgetUnavailableError):
        PgSharedBudget(a, "vps-1").reserve(KEYS, AT)
    assert a.proven_at() is None  # perte prouvée par la base
    with pytest.raises(LeaseError):
        a.heartbeat()
    assert a.proven_at() is None
    assert lease_fresh(b, time_b.monotonic())


def test_a_stale_heartbeat_without_takeover_only_erases_the_proof_until_the_next_beat(db: PgTestDatabase) -> None:
    """Battement périmé sans successeur : la réservation refusée efface la preuve sans exclure le processus ; un
    battement périmé seul n'est pas refusé, il rend la preuve (la base prouve la génération) et la réservation
    repasse."""
    sync_ceilings(db.as_role("tia_ops"), CEILINGS, config_sha256=SHA)
    time = FakeTime()
    a = holder(db, time)
    assert a.acquire() == 1
    age_heartbeat(db, 31)
    with pytest.raises(SharedBudgetUnavailableError):
        PgSharedBudget(a, "vps-1").reserve(KEYS, AT)
    assert a.proven_at() is None
    assert not a.excluded()
    a.heartbeat()
    assert a.proven_at() is not None
    assert lease_fresh(a, time.monotonic())
    assert PgSharedBudget(a, "vps-1").reserve(KEYS, AT) == 0.0


def lease_row(db: PgTestDatabase) -> tuple[object, ...]:
    with db.engine.begin() as connection:
        row = connection.execute(
            text("SELECT process_id, generation, heartbeat_at FROM tia.connector_leases WHERE terminal_ref = 'term-a'")
        ).one()
    return tuple(row)


def test_a_holder_whose_heartbeat_is_refused_after_a_takeover_is_excluded_and_leaves_the_successor_alone(
    db: PgTestDatabase,
) -> None:
    """B reprend après le silence de A ; le battement de A est refusé (autre génération) : A est exclu, ne fait plus
    aucun appel, et la ligne du bail reste celle de B, battement compris."""
    sync_ceilings(db.as_role("tia_ops"), CEILINGS, config_sha256=SHA)
    time_a, time_b = FakeTime(), FakeTime()
    a, b = holder(db, time_a), holder(db, time_b)
    assert a.acquire() == 1
    time_a.sleep(31)
    age_heartbeat(db, 31)
    assert b.acquire() == 2
    with pytest.raises(LeaseError, match="perdu"):
        a.heartbeat()
    assert a.excluded()
    before = lease_row(db)
    for call in (a.heartbeat, a.acquire):
        with pytest.raises(LeaseError, match="processus exclu"):
            call()
    with pytest.raises(SharedBudgetUnavailableError):
        PgSharedBudget(a, "vps-1").reserve(KEYS, AT)
    a.release()
    assert lease_row(db) == before
    assert before[1] == 2
    assert lease_fresh(b, time_b.monotonic())
    assert PgSharedBudget(b, "vps-1").reserve(KEYS, AT) == 0.0
