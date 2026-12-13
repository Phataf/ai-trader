"""Magasin et lecteur PostgreSQL de la quarantaine (migration 0011, numéro provisoire), sur des bases jetables.

Cas : mêmes scénarios que le magasin en mémoire ; aller-retour exact d'un contenu ; réponse enregistrée en entier ou
pas du tout ; deux collecteurs sur la même référence ; erreur typée sans contenu ni référence ; lecture selon chaque
usage ; marge et barrière.

Aucune exécution sans créneau PostgreSQL accordé par la coordination.
"""

from __future__ import annotations

import threading
import time
import traceback
from collections.abc import Iterator, Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import Engine, text
from structlog.testing import capture_logs

from tests import quarantine_scenarios as q
from tests.pg_support import PgTestDatabase
from traderia.core.contracts.sources import SourceItem
from traderia.core.ports import (
    DECISION_USES,
    VISIBILITY_MARGIN,
    FixedClock,
    LiveReadTooRecentError,
    SourceReadUnavailableError,
)
from traderia.sources import pg_store
from traderia.sources.adapter import FetchRequest, RawItem
from traderia.sources.budget import SourceBudget
from traderia.sources.fake import FakeSourceAdapter, fake_descriptor
from traderia.sources.manager import CollectOutcome, SourceManager
from traderia.sources.pg_reader import PgQuarantineReader
from traderia.sources.pg_store import PgQuarantineStore
from traderia.sources.rights import RightsPolicy
from traderia.sources.store import QuarantineConflictError, QuarantineUnavailableError
from traderia.storage.db import roles as r
from traderia.storage.db.streams import advisory_key

pytestmark = pytest.mark.integration

LEAK = "LEAK-MARKER-3b9e"


@pytest.fixture(scope="module")
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    """Une base pour le module : chaque test emploie sa propre source ou ses propres références."""
    with pg_db.child() as child:
        yield child


@pytest.fixture
def writer(db: PgTestDatabase) -> Engine:
    return db.as_role(r.SOURCES_SERVICE_ROLE)


@pytest.fixture
def store(writer: Engine) -> PgQuarantineStore:
    return PgQuarantineStore(writer)


def server_now(db: PgTestDatabase) -> datetime:
    with db.engine.connect() as connection:
        now: datetime = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    return now


def after_margin(db: PgTestDatabase) -> datetime:
    """Heure de la base, une fois sortie de la marge de visibilité."""
    instant = server_now(db)
    time.sleep(VISIBILITY_MARGIN.total_seconds() + 0.3)
    return instant


def count_of(db: PgTestDatabase, source_id: str) -> int:
    with db.engine.connect() as connection:
        return int(
            connection.execute(
                text("SELECT count(*) FROM tia.source_items WHERE source_id = :s"), {"s": source_id}
            ).scalar_one()
        )


def source() -> str:
    return "src-" + uuid4().hex[:12]


# --- magasin ----------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(q.SCENARIOS))
def test_the_database_follows_the_same_scenarios_as_the_memory(store: PgQuarantineStore, name: str) -> None:
    q.play(store, q.SCENARIOS[name]())


def test_a_refused_response_leaves_no_row_at_all(db: PgTestDatabase, store: PgQuarantineStore) -> None:
    source_id = source()
    first = q.make("v1", source_id=source_id)
    rival = q.make("v1-bis", source_id=source_id, external_ref=first.external_ref)
    with pytest.raises(QuarantineConflictError):
        store.put_batch([q.make("good", source_id=source_id), first, rival], q.FETCHED)
    assert count_of(db, source_id) == 0
    assert not store.contains(source_id, first.content_sha256)


def test_a_conflict_says_nothing_of_the_reference_nor_of_the_content(store: PgQuarantineStore) -> None:
    ref = f"{LEAK}-{uuid4().hex}"
    store.put_batch([q.make("v1", external_ref=ref)], q.FETCHED)
    with capture_logs() as logs, pytest.raises(QuarantineConflictError) as caught:
        store.put_batch([q.make(LEAK, title=LEAK, external_ref=ref)], q.FETCHED)
    assert "23505" in str(caught.value)  # c'est bien la base qui a tranché
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert LEAK not in "".join(traceback.format_exception(caught.value)) and LEAK not in repr(logs)


def test_the_unique_index_decides_between_two_open_transactions(writer: Engine, store: PgQuarantineStore) -> None:
    """Le second écrivain attend la validation du premier, puis reçoit le conflit et relit la tête de chaîne."""
    winner = q.make("winner")
    loser = q.make("loser", external_ref=winner.external_ref)
    with ThreadPoolExecutor(1) as pool:
        with writer.begin() as connection:
            connection.execute(pg_store._INSERT, pg_store.row_of(winner))
            pending = pool.submit(store.put_batch, [loser], q.FETCHED)
            time.sleep(0.5)
            assert not pending.done()
        with pytest.raises(QuarantineConflictError):
            pending.result(timeout=15)
    head = store.latest_for(winner.source_id, str(winner.external_ref))
    assert head is not None and head.item_id == winner.item_id


def test_two_managers_racing_on_one_reference_make_one_chain(db: PgTestDatabase, writer: Engine) -> None:
    source_id, meeting = source(), threading.Barrier(2, timeout=15)

    class Met(PgQuarantineStore):
        """Les deux collecteurs ont relu « aucune chaîne » avant que l'un d'eux écrive."""

        first = True

        def put_batch(self, items: Sequence[SourceItem], recorded_at: datetime) -> None:
            if self.first:
                self.first = False
                meeting.wait()
            super().put_batch(items, recorded_at)

    def collect(body: str) -> tuple[CollectOutcome, int]:
        calls: list[FetchRequest] = []

        def script(request: FetchRequest) -> Sequence[RawItem]:
            calls.append(request)
            return [RawItem(body=body, external_ref="n1")]

        manager = SourceManager(
            adapters=[FakeSourceAdapter(fake_descriptor(source_id, ["NEWS"]), script)],
            clock=FixedClock(q.FETCHED),
            budget=SourceBudget(),
            store=Met(writer),
        )
        return manager.collect(source_id, "NEWS"), len(calls)

    with ThreadPoolExecutor(2) as pool:
        results = [f.result(timeout=30) for f in [pool.submit(collect, "a"), pool.submit(collect, "b")]]
    assert all(outcome.ok and calls == 1 for outcome, calls in results)
    assert sorted(outcome.stored[0].revision for outcome, _ in results) == [1, 2]
    assert count_of(db, source_id) == 2


def test_two_collectors_store_the_same_unreferenced_content_once(
    db: PgTestDatabase, writer: Engine, store: PgQuarantineStore
) -> None:
    """Aucun index ne départage : le verrou de la source fait attendre le second, qui relit et trouve le contenu."""
    source_id = source()
    first = q.make("same", source_id=source_id, external_ref=None)
    second = q.make("same", source_id=source_id, external_ref=None)
    with ThreadPoolExecutor(1) as pool:
        with writer.begin() as connection:
            connection.execute(pg_store._LOCK, {"k": advisory_key("sources.dedup", source_id)})
            connection.execute(pg_store._INSERT, pg_store.row_of(first))
            pending = pool.submit(store.put_batch, [second], q.FETCHED)
            time.sleep(0.5)
            assert not pending.done()
        with pytest.raises(QuarantineConflictError):
            pending.result(timeout=15)
    assert count_of(db, source_id) == 1


# --- lecteur ----------------------------------------------------------------------------------------------------------


def test_the_reader_serves_exactly_what_was_stored_to_every_reader_role(
    db: PgTestDatabase, store: PgQuarantineStore
) -> None:
    source_id = source()
    original = q.complete_item(source_id)
    store.put_batch([original], q.FETCHED)
    instant = after_margin(db)
    policy = RightsPolicy({source_id: fake_descriptor(source_id, ["MACRO"])})
    for role in r.SOURCES_READERS:
        reader = PgQuarantineReader(db.as_role(role), policy)
        assert reader.visible_items(instant, uses=DECISION_USES, source_id=source_id).items == (original,)
        assert reader.visible_items(instant, uses=DECISION_USES, source_id=source_id, kind="NEWS").items == ()


def test_the_reader_checks_every_use(db: PgTestDatabase, store: PgQuarantineStore) -> None:
    source_id = source()
    items = q.items_by_denied_use(source_id)
    store.put_batch(list(items.values()), q.FETCHED)
    instant = after_margin(db)
    engine = db.as_role("tia_agent")
    q.check_every_use(lambda policy: PgQuarantineReader(engine, policy), items, source_id, instant)


def test_the_reader_replays_the_past_and_sees_only_the_latest_revision(
    db: PgTestDatabase, store: PgQuarantineStore
) -> None:
    source_id = source()
    policy = RightsPolicy({source_id: fake_descriptor(source_id, ["NEWS"])})
    reader = PgQuarantineReader(db.as_role("tia_agent"), policy)
    first = q.make("v1", source_id=source_id)
    before = server_now(db)
    store.put_batch([first], q.FETCHED)
    between = server_now(db)
    second = q.following(first, "v2")
    store.put_batch([second], q.FETCHED)

    def bodies(instant: datetime) -> list[str]:
        return [i.body for i in reader.visible_items(instant, uses=DECISION_USES, source_id=source_id).items]

    with pytest.raises(LiveReadTooRecentError):
        bodies(server_now(db))
    after = after_margin(db)
    assert (bodies(before), bodies(between), bodies(after)) == ([], ["v1"], ["v2"])


def test_a_held_fence_makes_the_reader_fail_closed(db: PgTestDatabase) -> None:
    held, release = threading.Event(), threading.Event()

    def hold() -> None:
        with db.engine.connect() as connection, connection.begin():
            connection.execute(
                text("SELECT pg_advisory_xact_lock_shared(:c, :k)"),
                {"c": r.SOURCES_COMMIT_FENCE[0], "k": r.SOURCES_COMMIT_FENCE[1]},
            )
            held.set()
            release.wait(20)

    reader: Any = PgQuarantineReader(db.as_role("tia_agent"), RightsPolicy({}))
    with ThreadPoolExecutor(1) as pool:
        holder = pool.submit(hold)
        try:
            assert held.wait(5)
            with pytest.raises(SourceReadUnavailableError) as caught:
                reader.visible_items(server_now(db) - timedelta(minutes=1), uses=DECISION_USES)
        finally:
            release.set()
        holder.result(timeout=10)
    assert caught.value.__cause__ is None and caught.value.__context__ is None


def test_one_unmarked_row_makes_every_read_fail(pg_db: PgTestDatabase) -> None:
    """Déclencheur désactivé par l'administrateur, dans une base à part : le contenu sain d'une autre source n'est plus
    servi non plus."""
    with pg_db.child() as child:
        store = PgQuarantineStore(child.as_role(r.SOURCES_SERVICE_ROLE))
        healthy, unmarked = source(), source()
        store.put_batch([q.make("healthy", source_id=healthy)], q.FETCHED)
        policy = RightsPolicy({healthy: fake_descriptor(healthy, ["NEWS"])})
        reader = PgQuarantineReader(child.as_role("tia_agent"), policy)
        before = after_margin(child)
        assert len(reader.visible_items(before, uses=DECISION_USES, source_id=healthy).items) == 1
        with child.engine.begin() as connection:
            connection.execute(text("ALTER TABLE tia.source_items DISABLE TRIGGER z_mark_visible"))
        store.put_batch([q.make("unmarked", source_id=unmarked)], q.FETCHED)
        with child.engine.begin() as connection:
            connection.execute(text("ALTER TABLE tia.source_items ENABLE TRIGGER z_mark_visible"))
        after = after_margin(child)
        with pytest.raises(SourceReadUnavailableError, match="visibility"):
            reader.visible_items(after, uses=DECISION_USES, source_id=healthy)
        # avant l'enregistrement fautif, la visibilité reste prouvée : le rejeu du passé n'est pas bloqué
        assert len(reader.visible_items(before, uses=DECISION_USES, source_id=healthy).items) == 1


def test_the_agent_role_cannot_collect(db: PgTestDatabase) -> None:
    """Un lecteur branché par erreur sur le magasin n'écrit rien : refus de droits, rendu indisponible."""
    with pytest.raises(QuarantineUnavailableError, match="42501"):
        PgQuarantineStore(db.as_role("tia_agent")).put_batch([q.make("b")], q.FETCHED)
