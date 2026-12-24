"""Une attente de verrou sur la ligne du bail n'exclut jamais le processus, sur un vrai serveur. CI seulement.

La connexion est celle du service simulé : ``lock_timeout=5s``, ``statement_timeout=10s``. Une autre session tient la
ligne du bail, comme le fait chaque passage d'une commande (``FOR SHARE``, migration 0018). PostgreSQL donne à ce délai
le code même par lequel les fonctions du bail prouvent une perte (``55P03``) : c'est ce qui rendait l'exclusion fausse.
"""

from __future__ import annotations

import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError

from tests.integration.test_pg_service_limits import limited
from tests.pg_support import PgTestDatabase
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db.budget import ConnectorLease, LeaseError

pytestmark = pytest.mark.integration

HOLD = text("SELECT 1 FROM tia.connector_leases WHERE terminal_ref = 'term-a' FOR SHARE")
LOCK_TIMEOUT, STATEMENT_TIMEOUT = 5, 10
CALLS = [
    pytest.param(ConnectorLease.heartbeat, id="heartbeat"),
    pytest.param(ConnectorLease.acquire, id="acquire"),
]


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


@pytest.fixture
def engine(db: PgTestDatabase) -> Iterator[Engine]:
    service = limited(db, "tia_exec")
    try:
        yield service
    finally:
        service.dispose()


@pytest.fixture
def lease(engine: Engine) -> ConnectorLease:
    held = ConnectorLease(engine, "term-a", "sim-s01", uuid.uuid4())
    held.acquire()
    return held


@contextmanager
def row_held(db: PgTestDatabase) -> Iterator[None]:
    with db.engine.begin() as other:
        other.execute(HOLD)
        yield


def test_the_same_code_comes_back_when_a_lock_limit_applies(
    db: PgTestDatabase, engine: Engine, lease: ConnectorLease
) -> None:
    """Le fait qui a rendu la correction nécessaire : le bail est bien à ce processus, et pourtant ``55P03``."""
    beat = text("SELECT tia.heartbeat_connector_lease('term-a', :process, :generation)")
    mine = {"process": lease.process_id, "generation": lease.token()}
    with row_held(db), pytest.raises(DBAPIError) as caught, engine.begin() as connection:
        connection.execute(text("SET LOCAL lock_timeout = '100ms'"))
        connection.execute(beat, mine)
    assert getattr(caught.value.orig, "sqlstate", None) == "55P03"
    with engine.begin() as connection:
        connection.execute(beat, mine)  # ligne rendue : le même battement est accepté


def test_a_row_released_after_the_session_lock_timeout_gives_an_ordinary_heartbeat(
    db: PgTestDatabase, lease: ConnectorLease
) -> None:
    taken, release = threading.Event(), threading.Event()

    def hold() -> None:
        with row_held(db):
            taken.set()
            release.wait(30)

    other = threading.Thread(target=hold)
    timer = threading.Timer(LOCK_TIMEOUT + 1.5, release.set)
    other.start()
    try:
        assert taken.wait(30)
        timer.start()
        begun = time.monotonic()
        lease.heartbeat()
        assert time.monotonic() - begun > LOCK_TIMEOUT
    finally:
        release.set()
        timer.cancel()
        other.join(30)
    assert not lease.excluded()
    assert lease.proven_at() is not None


@pytest.mark.parametrize("call", CALLS)
def test_a_row_held_up_to_the_statement_limit_never_excludes_the_process(
    db: PgTestDatabase, lease: ConnectorLease, call: Callable[[ConnectorLease], Any]
) -> None:
    begun = time.monotonic()
    with row_held(db), pytest.raises(LeaseError) as caught:
        call(lease)
    assert LOCK_TIMEOUT < time.monotonic() - begun < STATEMENT_TIMEOUT + 5  # attendue, puis bornée
    cause = caught.value.__cause__
    assert isinstance(cause, DBAPIError) and getattr(cause.orig, "sqlstate", None) == "57014"
    assert lease.proven_at() is None
    assert not lease.excluded()
    lease.heartbeat()
    assert lease.proven_at() is not None


def test_the_limit_of_the_session_is_back_after_the_call(lease: ConnectorLease, engine: Engine) -> None:
    lease.heartbeat()
    with engine.begin() as connection:
        assert connection.execute(text("SELECT current_setting('lock_timeout')")).scalar_one() == "5s"


def test_nothing_in_the_database_can_put_the_limit_back_or_raise_the_code(db: PgTestDatabase) -> None:
    """Ce qu'aucune lecture du code ne voit : un réglage porté par une fonction du bail, ou un déclencheur, une règle ou
    une contrainte ajoutés sur sa table, une fois toutes les migrations passées."""
    settings = text(
        "SELECT p.proname, p.proconfig FROM pg_catalog.pg_proc AS p "
        "JOIN pg_catalog.pg_namespace AS n ON n.oid = p.pronamespace WHERE n.nspname = 'tia' "
        "AND p.proname IN ('acquire_connector_lease', 'heartbeat_connector_lease') ORDER BY p.proname"
    )
    attached = text(
        "SELECT (SELECT count(*) FROM pg_catalog.pg_trigger WHERE tgrelid = t.oid) AS triggers, "
        "(SELECT count(*) FROM pg_catalog.pg_rewrite WHERE ev_class = t.oid) AS rules "
        "FROM pg_catalog.pg_class AS t WHERE t.oid = 'tia.connector_leases'::regclass"
    )
    with db.engine.connect() as connection:
        found = [(row.proname, list(row.proconfig)) for row in connection.execute(settings)]
        hooks = connection.execute(attached).one()
    only_path = ["search_path=pg_catalog, tia, pg_temp"]
    assert found == [("acquire_connector_lease", only_path), ("heartbeat_connector_lease", only_path)]
    assert (hooks.triggers, hooks.rules) == (0, 0)
