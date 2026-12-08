"""Visibilité après validation (migration 0006) et lecture PostgreSQL du laboratoire (``PgLabReader``), sur des bases
jetables. Preuve : barrière de validation (verrou consultatif) ; la marge de 5 s n'est qu'une protection
complémentaire (docs/lab/registre-schema-0006.md).

Cas : conformité partagée avec ``InMemoryLabReader`` ; (a) transaction longue ; (b) transaction annulée ; (c) marques
écrites par la base seule, en ajout seul ; (d) lecture en direct pendant une transaction ouverte = rejeu ; (e)
migration (montée, descente, refus, délais du rôle) ; (f) ``SET CONSTRAINTS IMMEDIATE`` ; (g) instantané antérieur à la
barrière ; (h) validation plus longue que la marge ; (i) écrivain arrivé pendant la barrière ; (j) barrière bloquée ;
(k) verrou partagé bloqué ; (l) écritures concurrentes, lecture en direct = rejeu, et temps de blocage des écrivains.
Durée : environ une minute (la marge de 5 s est une constante, jamais raccourcie pour les tests).
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import Connection, Engine, text
from sqlalchemy.exc import DBAPIError

from tests.contract.test_lab_contracts import knowledge as knowledge_entry
from tests.contract.test_lab_contracts import regime as regime_state
from tests.pg_support import PgTestDatabase
from traderia.core.contracts.lab import KnowledgeEntry, RegimeState
from traderia.core.ports import VISIBILITY_MARGIN, LabReadUnavailableError, LiveReadTooRecentError
from traderia.core.provenance import EnvironmentKind
from traderia.lab.memory import PgLabReader
from traderia.lab.registry import PgLabRegistry
from traderia.lab.registry.store import insert_row
from traderia.storage.db import migrate
from traderia.storage.db import roles as r

pytestmark = pytest.mark.integration

FENCE = {"c": r.LAB_COMMIT_FENCE[0], "k": r.LAB_COMMIT_FENCE[1]}
PAST = datetime.fromisoformat("2026-12-06T12:00:00+00:00")
MARGIN_WAIT = VISIBILITY_MARGIN.total_seconds() + 0.3
US = timedelta(microseconds=1)


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child() as child:
        yield child


@pytest.fixture
def writer(db: PgTestDatabase) -> Engine:
    return db.as_role("tia_lab")


@pytest.fixture
def reader(db: PgTestDatabase) -> PgLabReader:
    return PgLabReader(db.as_role("tia_agent"))


def hypothesis(**over: Any) -> KnowledgeEntry:
    base: dict[str, Any] = {
        "status": "HYPOTHESIS",
        "claim": "TECHNICAL",
        "evidence_experiment_ids": (),
        "data_origins": (),
        "evidence_data_until": None,
        "revision": 1,
        "created_at": PAST,
        "updated_at": PAST,
    }
    return knowledge_entry(**(base | over))


def live_regime(now: datetime, **over: Any) -> RegimeState:
    """État de régime valide autour de l'heure réelle de la base (``usable_at`` compare à des instants réels)."""
    base: dict[str, Any] = {
        "as_of": now - timedelta(hours=1),
        "available_at": now - timedelta(minutes=59),
        "valid_until": now + timedelta(hours=1),
        "model_trained_until": now - timedelta(days=30),
    }
    return regime_state(**(base | over))


def server_now(engine: Engine) -> datetime:
    with engine.connect() as connection:
        now: datetime = connection.execute(text("SELECT clock_timestamp()")).scalar_one()
    return now


DB_CLOCK_SLACK_SECONDS = 10.0
"""Borne de l'attente au-delà de la durée prévue : un retard plus long fait échouer le test, il ne l'allonge pas."""


def wait_for_db_clock(engine: Engine, target: datetime) -> None:
    """Attend que l'horloge **de la base** atteigne ``target``.

    La barrière lit son instant ``L`` par ``clock_timestamp()`` sur le serveur ; une attente mesurée côté client
    (``time.sleep``) ne garantit pas ``L - VISIBILITY_MARGIN >= t`` : écart entre l'horloge de l'hôte et celle du
    conteneur, ordonnancement. L'attente se règle donc sur l'horloge de la base, avec une échéance bornée. La règle
    vérifiée (marge, barrière, erreurs, rejeu) ne change pas : seul le moment de la lecture est mieux choisi."""
    expected = max(0.0, (target - server_now(engine)).total_seconds())
    deadline = time.monotonic() + expected + DB_CLOCK_SLACK_SECONDS
    while server_now(engine) < target:
        if time.monotonic() > deadline:
            pytest.fail(f"horloge de la base : {target.isoformat()} non atteint dans le délai borné")
        time.sleep(0.05)


def add_knowledge(connection: Connection, entry: KnowledgeEntry) -> None:
    insert_row(connection, "knowledge_revisions", entry, {"data_origin": None})


def mark_of(engine: Engine, entry: KnowledgeEntry) -> tuple[datetime, datetime] | None:
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT recorded_at, visible_from FROM lab.knowledge_visibility "
                "WHERE knowledge_id = :k AND revision = :r"
            ),
            {"k": entry.knowledge_id, "r": entry.revision},
        ).one_or_none()
    return None if row is None else (row.recorded_at, row.visible_from)


def visible_by_rule_only(engine: Engine, instant: datetime) -> set[UUID]:
    """Règle à trois termes **sans** barrière : ce qu'une lecture fondée sur la seule marge verrait."""
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT k.knowledge_id FROM lab.knowledge_revisions AS k "
                "JOIN lab.knowledge_visibility AS v USING (knowledge_id, revision) "
                "WHERE k.recorded_at <= :t AND v.visible_from <= :t"
            ),
            {"t": instant},
        ).scalars()
        return set(rows)


def in_thread(target: Callable[[], None]) -> tuple[threading.Thread, list[BaseException]]:
    errors: list[BaseException] = []

    def run() -> None:
        try:
            target()
        except BaseException as error:  # transmis au fil principal et vérifié par le test
            errors.append(error)

    thread = threading.Thread(target=run)
    thread.start()
    return thread, errors


def hold_lock(engine: Engine, function: str, seconds: float, held: threading.Event) -> Callable[[], None]:
    def target() -> None:
        with engine.connect() as connection, connection.begin():
            connection.execute(text(f"SELECT {function}(:c, :k)"), FENCE)
            held.set()
            connection.execute(text("SELECT pg_sleep(:s)"), {"s": seconds})

    return target


# --- conformité partagée avec InMemoryLabReader (tests/contract/test_lab_read_port.py) --------------------------------


def test_pg_reader_follows_the_shared_conformance_rules(
    db: PgTestDatabase, writer: Engine, reader: PgLabReader
) -> None:
    lab = PgLabRegistry(writer)
    first = hypothesis(tags=("momentum",))
    lab.add_knowledge(first)
    time.sleep(0.05)
    second = first.model_copy(update={"revision": 2, "updated_at": PAST + timedelta(hours=1)})
    lab.add_knowledge(second)
    synthetic = hypothesis(claim="SYNTHETIC", tags=("costs",))
    lab.add_knowledge(synthetic)
    now = server_now(db.engine)
    old = live_regime(now)
    new = live_regime(now, as_of=now - timedelta(minutes=30), available_at=now - timedelta(minutes=29))
    other_timeframe = live_regime(now, timeframe="M15")
    expired = live_regime(now, valid_until=now - timedelta(minutes=1))
    recomputed = live_regime(now, as_of=now - timedelta(hours=3), available_at=now)  # recalculé après coup
    for state in (old, new, other_timeframe, expired, recomputed):
        lab.add_regime_state(state)
    wait_for_db_clock(db.engine, server_now(db.engine) + VISIBILITY_MARGIN)  # toutes les marques sont lisibles

    v1, v2 = (mark_of(writer, e) for e in (first, second))
    assert v1 is not None and v2 is not None
    # invisible avant sa validation ; la révision suivante seulement après la sienne
    assert first.knowledge_id not in reader.knowledge_as_of(v1[1] - US)
    assert reader.knowledge_as_of(v1[1])[first.knowledge_id].revision == 1
    assert reader.knowledge_as_of(v2[1] - US)[first.knowledge_id].revision == 1
    assert reader.knowledge_as_of(v2[1])[first.knowledge_id].revision == 2
    # filtres
    t = server_now(db.engine) - VISIBILITY_MARGIN
    assert set(reader.knowledge_as_of(t, claims=frozenset({"SYNTHETIC"}))) == {synthetic.knowledge_id}
    assert set(reader.knowledge_as_of(t, tags=frozenset({"momentum"}))) == {first.knowledge_id}
    assert reader.knowledge_as_of(t, claims=frozenset({"MARKET"})) == {}
    # régimes : utilisables à t, du plus récent au plus ancien ; autre unité, expiré : absents
    found = reader.regime_states(t, scope="SYMBOL", timeframe="H1", symbol="XAUUSD")
    assert [s.state_id for s in found] == [recomputed.state_id, new.state_id, old.state_id]
    assert [s.state_id for s in reader.regime_states(t, scope="SYMBOL", timeframe="M15", symbol="XAUUSD")] == [
        other_timeframe.state_id
    ]
    # recalculé après coup : admis par le contrat bien avant, jamais servi avant son enregistrement visible
    with writer.connect() as connection:
        shown = connection.execute(
            text("SELECT visible_from FROM lab.regime_visibility WHERE state_id = :s"), {"s": recomputed.state_id}
        ).scalar_one()
    assert recomputed.usable_at(shown - timedelta(minutes=30))
    early = reader.regime_states(shown - US, scope="SYMBOL", timeframe="H1", symbol="XAUUSD")
    assert recomputed.state_id not in {s.state_id for s in early}
    # lecture en direct dans la marge : refusée
    for instant in (server_now(db.engine), server_now(db.engine) - VISIBILITY_MARGIN + timedelta(milliseconds=200)):
        with pytest.raises(LiveReadTooRecentError):
            reader.knowledge_as_of(instant)
        with pytest.raises(LiveReadTooRecentError):
            reader.regime_states(instant, scope="SYMBOL", timeframe="H1", symbol="XAUUSD")


# --- (a) transaction longue, (b) transaction annulée -----------------------------------------------------------------


def test_a_long_transaction_is_marked_visible_at_its_commit_not_at_its_insert(writer: Engine) -> None:
    entry = hypothesis()
    with writer.connect() as connection, connection.begin():
        add_knowledge(connection, entry)
        connection.execute(text("SELECT pg_sleep(1.5)"))
        assert mark_of(writer, entry) is None  # autre session : rien avant la validation
    mark = mark_of(writer, entry)
    assert mark is not None
    recorded_at, visible_from = mark
    assert visible_from - recorded_at >= timedelta(seconds=1.5)


def test_a_rolled_back_transaction_leaves_neither_row_nor_mark(writer: Engine, reader: PgLabReader) -> None:
    entry = hypothesis()
    with writer.connect() as connection:
        transaction = connection.begin()
        add_knowledge(connection, entry)
        transaction.rollback()
    with writer.connect() as connection:
        rows = connection.execute(text("SELECT count(*) FROM lab.knowledge_revisions")).scalar_one()
        marks = connection.execute(text("SELECT count(*) FROM lab.knowledge_visibility")).scalar_one()
    assert rows == 0 and marks == 0
    assert reader.knowledge_as_of(PAST + timedelta(hours=1)) == {}


# --- (c) marques écrites par la base seule ---------------------------------------------------------------------------


def test_marks_are_written_by_the_database_only_and_never_change(db: PgTestDatabase, writer: Engine) -> None:
    entry = hypothesis()
    PgLabRegistry(writer).add_knowledge(entry)
    direct = (
        "INSERT INTO lab.knowledge_visibility (knowledge_id, revision, recorded_at, visible_from) "
        "VALUES (:k, 1, now(), now())"
    )
    for role, expected in (("tia_lab", "permission denied"), ("tia_agent", "permission denied")):
        with pytest.raises(DBAPIError, match=expected), db.as_role(role).begin() as connection:
            connection.execute(text(direct), {"k": entry.knowledge_id})
    owner = db.as_role(r.OWNER_ROLE)
    with pytest.raises(DBAPIError, match=r"lab\.mark_visible seulement"), owner.begin() as connection:
        connection.execute(text(direct), {"k": entry.knowledge_id})
    for change in (
        "UPDATE lab.knowledge_visibility SET visible_from = visible_from - interval '1 hour'",
        "DELETE FROM lab.knowledge_visibility",
        "TRUNCATE lab.knowledge_visibility",
    ):
        with pytest.raises(DBAPIError), owner.begin() as connection:
            connection.execute(text(change))
    with db.engine.connect() as connection:
        definer = connection.execute(
            text("SELECT prosecdef, proconfig FROM pg_proc WHERE oid = 'lab.mark_visible()'::regprocedure")
        ).one()
        public = connection.execute(
            text("SELECT has_function_privilege('tia_agent', 'lab.mark_visible()', 'EXECUTE')")
        ).scalar_one()
    assert definer.prosecdef
    assert set(definer.proconfig) == {"search_path=pg_catalog, lab", f"lock_timeout={r.LAB_FENCE_LOCK_TIMEOUT}"}
    assert not public


# --- (d) lecture en direct pendant une transaction ouverte = rejeu ---------------------------------------------------


def test_a_live_read_during_an_open_transaction_equals_its_later_replay(
    db: PgTestDatabase, writer: Engine, reader: PgLabReader
) -> None:
    entry = hypothesis()
    opened = server_now(db.engine)
    inserted = threading.Event()

    def long_writer() -> None:
        with writer.connect() as connection, connection.begin():
            add_knowledge(connection, entry)
            inserted.set()
            connection.execute(text("SELECT pg_sleep(:s)"), {"s": MARGIN_WAIT + 1.5})

    thread, errors = in_thread(long_writer)
    assert inserted.wait(5)
    instant = opened + timedelta(milliseconds=500)
    wait_for_db_clock(db.engine, instant + VISIBILITY_MARGIN)  # hors de la marge, la transaction toujours ouverte
    started = time.monotonic()
    live = reader.knowledge_as_of(instant)  # la transaction ouverte ne bloque pas la barrière
    assert time.monotonic() - started < 1.0
    assert live == {}
    thread.join()
    assert not errors
    mark = mark_of(writer, entry)
    assert mark is not None and mark[0] <= instant < mark[1]  # enregistrée avant t, validée après
    assert reader.knowledge_as_of(instant) == live  # rejeu exact
    with pytest.raises(LiveReadTooRecentError):  # validée à l'instant : encore dans la marge
        reader.knowledge_as_of(mark[1])
    wait_for_db_clock(db.engine, mark[1] + VISIBILITY_MARGIN)
    assert set(reader.knowledge_as_of(mark[1])) == {entry.knowledge_id}


# --- (e) migration ---------------------------------------------------------------------------------------------------


def _role_settings(engine: Engine) -> set[str]:
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT unnest(setconfig) FROM pg_db_role_setting AS s JOIN pg_roles AS r ON r.oid = s.setrole "
                "JOIN pg_database AS d ON d.oid = s.setdatabase "
                "WHERE r.rolname = 'tia_lab' AND d.datname = current_database()"
            )
        ).scalars()
        return set(rows)


def _lab_tables(engine: Engine) -> set[str]:
    with engine.connect() as connection:
        return set(connection.execute(text("SELECT tablename FROM pg_tables WHERE schemaname = 'lab'")).scalars())


def test_0006_goes_up_down_and_up_and_refuses_existing_rows(pg_db: PgTestDatabase) -> None:
    expected_settings = {f"{name}={value}" for name, value in r.LAB_ROLE_TIMEOUTS.items()}
    marks = set(r.LAB_VISIBILITY_TABLES)
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, "0003", environment_kind=EnvironmentKind.SIMULATION)
        with engine.begin() as connection:  # une connaissance existante : elle n'aurait pas de marque
            connection.execute(text(f"SET LOCAL ROLE {r.OWNER_ROLE}"))
            add_knowledge(connection, hypothesis())
        with pytest.raises(DBAPIError, match="migration 0006"):
            migrate.upgrade(engine, "0006")
        assert migrate.current_revision(engine) == "0003"
        assert _role_settings(engine) == set()
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, "0006", environment_kind=EnvironmentKind.SIMULATION)  # la 0006, pas la tête
        assert migrate.current_revision(engine) == "0006"
        assert marks <= _lab_tables(engine)
        assert _role_settings(engine) == expected_settings
        migrate.downgrade(engine, "0003")
        assert not marks & _lab_tables(engine)
        assert _role_settings(engine) == set()
        with engine.connect() as connection:
            leftovers = connection.execute(
                text("SELECT count(*) FROM pg_constraint WHERE conname = 'market_conclusion_needs_verified_prudence'")
            ).scalar_one()
        assert leftovers == 0
        migrate.upgrade(engine, "0006")
        assert migrate.current_revision(engine) == "0006"
        with engine.begin() as connection:  # une marque existe : la descente la perdrait
            connection.execute(text(f"SET LOCAL ROLE {r.OWNER_ROLE}"))
            add_knowledge(connection, hypothesis())
        with pytest.raises(DBAPIError, match="descente de la 0006"):
            migrate.downgrade(engine, "0003")
        assert migrate.current_revision(engine) == "0006"


# --- (f) SET CONSTRAINTS IMMEDIATE ----------------------------------------------------------------------------------


def test_immediate_constraints_mark_early_but_the_fence_still_waits_for_the_commit(
    writer: Engine, reader: PgLabReader
) -> None:
    """Cas honnête : ``SET CONSTRAINTS ALL IMMEDIATE`` (interdit par la garde statique) horodate la marque avant la
    fin de la transaction ; le verrou partagé, gardé jusqu'à la validation, fait attendre la barrière : sûr, mais
    bloquant. La marque précède alors la visibilité : seule la barrière la rattrape."""
    entry = hypothesis()
    marked = threading.Event()

    def immediate_writer() -> None:
        with writer.connect() as connection, connection.begin():
            add_knowledge(connection, entry)
            connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
            marked.set()
            connection.execute(text("SELECT pg_sleep(2)"))

    thread, errors = in_thread(immediate_writer)
    assert marked.wait(5)
    time.sleep(0.2)
    started = time.monotonic()
    reader.fence()
    waited = time.monotonic() - started
    thread.join()
    assert not errors
    assert waited >= 1.5  # la barrière n'est passée qu'à la validation, 2 s après la marque


# --- (g) instantané antérieur à la barrière --------------------------------------------------------------------------


def test_a_snapshot_taken_before_the_fence_misses_marked_rows(
    db: PgTestDatabase, writer: Engine, reader: PgLabReader
) -> None:
    """Danger que la lecture évite : un instantané ``REPEATABLE READ`` pris avant la barrière ignore une ligne validée
    ensuite, même si sa marque précède l'heure de la barrière. ``PgLabReader`` lit toujours dans une transaction
    ouverte après la barrière."""
    entry = hypothesis()
    agent = db.as_role("tia_agent")
    with agent.connect().execution_options(isolation_level="REPEATABLE READ") as early, early.begin():
        early.execute(text("SELECT count(*) FROM lab.knowledge_revisions")).scalar_one()  # instantané pris ici
        PgLabRegistry(writer).add_knowledge(entry)
        fenced = reader.fence()
        mark = mark_of(writer, entry)
        assert mark is not None and mark[1] <= fenced
        stale = early.execute(
            text("SELECT count(*) FROM lab.knowledge_visibility WHERE visible_from <= :t"), {"t": fenced}
        ).scalar_one()
        assert stale == 0  # l'ancien instantané ne la voit pas
    assert entry.knowledge_id in visible_by_rule_only(agent, fenced)  # transaction ouverte après la barrière


# --- (h) validation plus longue que la marge -------------------------------------------------------------------------


def test_a_commit_slower_than_the_margin_is_caught_by_the_fence_not_by_the_margin(
    db: PgTestDatabase, writer: Engine, reader: PgLabReader
) -> None:
    """La marque est horodatée, puis la validation traîne plus que la marge (déclencheur différé de test qui dort,
    comme un disque ou une réplication synchrone lents). Une lecture fondée sur la seule marge manque la ligne et le
    rejeu la verrait ; la barrière attend la validation et la lecture la voit."""
    owner = db.as_role(r.OWNER_ROLE)
    with owner.begin() as connection:
        connection.execute(
            text(
                "CREATE FUNCTION lab.test_slow_commit() RETURNS trigger LANGUAGE plpgsql AS "
                "$$ BEGIN PERFORM pg_sleep(8); RETURN NULL; END $$"
            )
        )
        connection.execute(
            text(
                "CREATE CONSTRAINT TRIGGER zz_test_slow_commit AFTER INSERT ON lab.knowledge_revisions "
                "DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION lab.test_slow_commit()"
            )
        )
    entry = hypothesis()
    started = server_now(db.engine)
    thread, errors = in_thread(lambda: PgLabRegistry(writer).add_knowledge(entry))
    instant = started + timedelta(seconds=1)
    wait_for_db_clock(db.engine, instant + VISIBILITY_MARGIN)  # vers started + 6 s ; validation vers started + 8 s
    assert instant <= server_now(db.engine) - VISIBILITY_MARGIN  # la marge seule autoriserait cette lecture
    assert entry.knowledge_id not in visible_by_rule_only(db.as_role("tia_agent"), instant)  # ... et manquerait
    live = reader.knowledge_as_of(instant)  # la barrière attend la validation
    thread.join()
    assert not errors
    mark = mark_of(writer, entry)
    assert mark is not None and mark[1] <= instant  # précondition : marque antérieure à l'instant lu
    assert entry.knowledge_id in live
    assert reader.knowledge_as_of(instant) == live  # rejeu identique


# --- (i) écrivain arrivé pendant la barrière, (j) barrière bloquée, (k) verrou partagé bloqué ------------------------


def test_a_writer_arriving_during_the_fence_is_stamped_after_it(
    db: PgTestDatabase, writer: Engine, reader: PgLabReader
) -> None:
    entry = hypothesis()
    agent = db.as_role("tia_agent")
    with agent.connect() as fence, fence.begin():
        fenced = fence.execute(text("SELECT pg_advisory_xact_lock(:c, :k), clock_timestamp()"), FENCE).one()[1]
        thread, errors = in_thread(lambda: PgLabRegistry(writer).add_knowledge(entry))
        time.sleep(1.0)
        assert thread.is_alive()  # validation en attente du verrou partagé
        assert mark_of(writer, entry) is None
    thread.join()
    assert not errors
    mark = mark_of(writer, entry)
    assert mark is not None and mark[1] > fenced
    after = reader.fence()
    assert mark[1] <= after and entry.knowledge_id in visible_by_rule_only(agent, after)


def test_a_stuck_fence_makes_the_writer_abort_its_whole_transaction(db: PgTestDatabase, writer: Engine) -> None:
    held = threading.Event()
    holder, holder_errors = in_thread(hold_lock(db.as_role("tia_ui"), "pg_advisory_xact_lock", 7, held))
    assert held.wait(5)
    entry = hypothesis()
    with pytest.raises(DBAPIError) as caught:
        PgLabRegistry(writer).add_knowledge(entry)
    assert getattr(caught.value.orig, "sqlstate", None) == "55P03"  # lock_not_available
    holder.join()
    assert not holder_errors
    with writer.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM lab.knowledge_revisions")).scalar_one() == 0


def test_a_stuck_shared_holder_makes_the_reader_fail_closed(db: PgTestDatabase, reader: PgLabReader) -> None:
    held = threading.Event()
    holder, holder_errors = in_thread(hold_lock(db.as_role("tia_ui"), "pg_advisory_xact_lock_shared", 7, held))
    assert held.wait(5)
    started = time.monotonic()
    with pytest.raises(LabReadUnavailableError):
        reader.knowledge_as_of(PAST + timedelta(hours=1))
    assert time.monotonic() - started < 6.5
    holder.join()
    assert not holder_errors


# --- (l) écritures concurrentes : lecture en direct = rejeu ; temps de blocage des écrivains -------------------------


def test_concurrent_writers_live_reads_equal_replays_and_writers_barely_wait(
    db: PgTestDatabase, writer: Engine, reader: PgLabReader
) -> None:
    stop = threading.Event()
    commit_seconds: list[float] = []
    lock = threading.Lock()

    def write_loop() -> None:
        lab = PgLabRegistry(writer)
        while not stop.is_set():
            started = time.monotonic()
            lab.add_knowledge(hypothesis())
            with lock:
                commit_seconds.append(time.monotonic() - started)
            time.sleep(0.01)

    fence_seconds: list[float] = []

    def fence_loop() -> None:
        while not stop.is_set():
            started = time.monotonic()
            reader.fence()
            fence_seconds.append(time.monotonic() - started)

    workers = [in_thread(write_loop) for _ in range(3)] + [in_thread(fence_loop)]
    observed: list[tuple[datetime, frozenset[UUID]]] = []
    deadline = time.monotonic() + 4.0 + MARGIN_WAIT
    time.sleep(MARGIN_WAIT - 1.0)
    while time.monotonic() < deadline:
        instant = server_now(db.engine) - VISIBILITY_MARGIN - timedelta(milliseconds=50)
        observed.append((instant, frozenset(reader.knowledge_as_of(instant))))
        time.sleep(0.1)
    stop.set()
    for thread, errors in workers:
        thread.join()
        assert not errors
    assert len(observed) >= 10 and len(commit_seconds) >= 30
    assert len({ids for _, ids in observed}) > 1  # les lectures ont bien couvert des écritures en cours
    for instant, ids in observed:
        assert frozenset(reader.knowledge_as_of(instant)) == ids  # rejeu exact de chaque lecture en direct
    worst = max(commit_seconds)
    assert worst < 1.0, f"blocage maximal d'un écrivain : {worst:.3f} s"
    assert max(fence_seconds) < 1.0
