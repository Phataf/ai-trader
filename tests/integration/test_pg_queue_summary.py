"""Vue d'agrégats des files pour l'interface (migration 0009 provisoire, jalon 4.2) et lecture de l'API sous
``tia_ui``.

Schéma approuvé par la coordination le 2026-12-08 : lecteur ``tia_ui`` seul, vue aux droits du propriétaire avec
``security_barrier``, aucune colonne de contenu. Les tests passent sur une base fille SIMULATION et une base fille
OPERATIONAL. Ils prouvent aussi que l'API lit en transaction READ ONLY, et qu'une vue absente se lit « non déployée »,
jamais zéro.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.pg_support import PgTestDatabase
from traderia.api import read as api_read
from traderia.api.accounts import DeclaredAccounts
from traderia.api.schemas import Availability
from traderia.api.views import Assembler
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db import migrate
from traderia.storage.db import roles as r
from traderia.storage.db.queues import PgQueue

pytestmark = pytest.mark.integration

NOW = datetime(2026, 12, 8, 9, 0, tzinfo=UTC)
LEASE = timedelta(seconds=30)
VIEW = f"tia.{r.QUEUE_SUMMARY_VIEW}"
OTHER_SERVICES = tuple(role for role in r.ALL_SERVICE_ROLES if role not in r.QUEUE_SUMMARY_READERS)


@pytest.fixture(scope="module", params=[EnvironmentKind.SIMULATION, EnvironmentKind.OPERATIONAL], ids=str)
def db(pg_db: PgTestDatabase, request: pytest.FixtureRequest) -> Iterator[PgTestDatabase]:
    """Base fille peuplée une fois : sur ``control.intents``, une lettre morte, un message traité, un message
    réclamé et deux prêts ; sur ``exec.commands``, un message prêt."""
    with pg_db.child(kind=request.param) as database:
        clock = FixedClock(NOW)
        producer = PgQueue(database.as_role("tia_strategy"), "control.intents", clock, lease=LEASE)
        consumer = PgQueue(database.as_role("tia_control"), "control.intents", clock, lease=LEASE)
        producer.publish("k-dead", {"n": 1}, available_at=NOW - timedelta(minutes=10), max_attempts=1)
        producer.publish("k-done", {"n": 2}, available_at=NOW - timedelta(minutes=5))
        producer.publish("k-claimed", {"n": 3}, available_at=NOW - timedelta(minutes=3))
        producer.publish("k-ready", {"n": 4}, available_at=NOW - timedelta(minutes=2))
        producer.publish("k-later", {"n": 5}, available_at=NOW + timedelta(minutes=1))
        (dead,) = consumer.claim("w-1")
        assert dead.dedup_key == "k-dead" and consumer.fail(dead, "motif court") is False
        (done,) = consumer.claim("w-1")
        assert done.dedup_key == "k-done"
        consumer.ack(done)
        (claimed,) = consumer.claim("w-1")
        assert claimed.dedup_key == "k-claimed"
        PgQueue(database.as_role("tia_control"), "exec.commands", clock).publish("c-1", {"n": 6}, available_at=NOW)
        yield database


def _summary(db: PgTestDatabase) -> dict[tuple[str, str], dict[str, object]]:
    with db.as_role("tia_ui").connect() as connection:
        rows = connection.execute(text(f"SELECT * FROM {VIEW}")).mappings().all()  # noqa: S608 - constante
    return {(str(row["queue"]), str(row["status"])): dict(row) for row in rows}


# 1. Agrégats exacts sous tia_ui ; les messages traités n'apparaissent pas.
def test_tia_ui_reads_exact_aggregates_per_queue_and_status(db: PgTestDatabase) -> None:
    summary = _summary(db)
    assert set(summary) == {
        ("control.intents", "dead"),
        ("control.intents", "claimed"),
        ("control.intents", "ready"),
        ("exec.commands", "ready"),
    }
    dead, claimed, ready = (summary["control.intents", s] for s in ("dead", "claimed", "ready"))
    assert (dead["messages"], dead["oldest_available_at"], dead["earliest_lease_until"], dead["max_attempts_seen"]) == (
        1,
        NOW - timedelta(minutes=10),
        None,
        1,
    )
    assert (claimed["messages"], claimed["earliest_lease_until"], claimed["max_attempts_seen"]) == (1, NOW + LEASE, 1)
    assert (ready["messages"], ready["oldest_available_at"], ready["earliest_lease_until"]) == (
        2,
        NOW - timedelta(minutes=2),
        None,
    )
    assert ready["max_attempts_seen"] == 0
    assert summary["exec.commands", "ready"]["messages"] == 1
    with db.engine.connect() as connection:  # instants de création : ceux de la base, comparés à la table
        oldest = connection.execute(
            text("SELECT min(created_at) FROM tia.queue_messages WHERE queue = 'control.intents' AND status = 'ready'")
        ).scalar_one()
    assert ready["oldest_created_at"] == oldest


# 2. La table est interdite à tia_ui, qui n'en lit que la vue.
def test_tia_ui_cannot_read_the_queue_table(db: PgTestDatabase) -> None:
    with db.as_role("tia_ui").connect() as connection, pytest.raises(DBAPIError, match="permission denied"):
        connection.execute(text("SELECT count(*) FROM tia.queue_messages"))


# 3. Colonnes exactement celles convenues : aucune colonne de contenu ajoutée sans qu'un test casse.
def test_view_columns_are_exactly_the_agreed_list(db: PgTestDatabase) -> None:
    with db.engine.connect() as connection:
        columns = connection.execute(
            text(
                "SELECT column_name FROM information_schema.columns WHERE table_schema = 'tia' AND table_name = :v "
                "ORDER BY ordinal_position"
            ),
            {"v": r.QUEUE_SUMMARY_VIEW},
        ).scalars()
        assert tuple(columns) == r.QUEUE_SUMMARY_COLUMNS
    forbidden = {"body_json", "dedup_key", "producer", "claimed_by", "last_error", "message_id"}
    assert forbidden.isdisjoint(r.QUEUE_SUMMARY_COLUMNS)


# 4. Aucun autre rôle de service ne lit la vue ; PUBLIC n'a aucun droit.
@pytest.mark.parametrize("role", OTHER_SERVICES)
def test_other_service_roles_are_denied(db: PgTestDatabase, role: str) -> None:
    with db.as_role(role).connect() as connection, pytest.raises(DBAPIError, match="permission denied"):
        connection.execute(text(f"SELECT count(*) FROM {VIEW}"))  # noqa: S608 - constante


def test_public_has_no_privilege_on_the_view(db: PgTestDatabase) -> None:
    with db.engine.connect() as connection:
        granted = connection.execute(
            text(
                "SELECT bool_or(has_table_privilege('public', :v, p)) FROM unnest(ARRAY['SELECT', 'INSERT', "
                "'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER']) AS p"
            ),
            {"v": VIEW},
        ).scalar_one()
    assert granted is False


# 5. Lecture seule pour tia_ui aussi.
@pytest.mark.parametrize(
    "statement",
    [
        "INSERT INTO tia.queue_summary (queue, status) VALUES ('control.intents', 'ready')",
        "UPDATE tia.queue_summary SET messages = 0",
        "DELETE FROM tia.queue_summary",
    ],
    ids=["insert", "update", "delete"],
)
def test_tia_ui_cannot_write_through_the_view(db: PgTestDatabase, statement: str) -> None:
    with db.as_role("tia_ui").begin() as connection, pytest.raises(DBAPIError):
        connection.execute(text(statement))


# 6. Propriétaire, options de la vue, et dépendance explicite : la RLS de queue_messages n'est pas forcée.
def test_view_owner_options_and_rls_dependency(db: PgTestDatabase) -> None:
    with db.engine.connect() as connection:
        view = connection.execute(
            text(
                "SELECT pg_get_userbyid(c.relowner) AS owner, coalesce(c.reloptions, '{}') AS options "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'tia' AND c.relname = :v AND c.relkind = 'v'"
            ),
            {"v": r.QUEUE_SUMMARY_VIEW},
        ).one()
        table = connection.execute(
            text("SELECT relrowsecurity, relforcerowsecurity FROM pg_class WHERE oid = 'tia.queue_messages'::regclass")
        ).one()
    assert view.owner == r.OWNER_ROLE
    assert "security_barrier=true" in view.options
    assert not any(option.startswith("security_invoker") for option in view.options)
    assert table.relrowsecurity is True
    assert table.relforcerowsecurity is False  # sinon la vue rendrait zéro ligne sans erreur


# 7. Une seule tête ; descente puis remontée propres, à une révision explicite.
def test_single_head_and_clean_down_then_up(pg_db: PgTestDatabase) -> None:
    config = Config()
    config.set_main_option("script_location", str(migrate.MIGRATIONS_DIR))
    heads = ScriptDirectory.from_config(config).get_heads()
    assert len(heads) == 1
    with pg_db.scratch() as engine:
        migrate.upgrade(engine, "0009", environment_kind=EnvironmentKind.SIMULATION)
        migrate.downgrade(engine, "0008")
        with engine.connect() as connection:
            assert connection.execute(text("SELECT to_regclass(:v)"), {"v": VIEW}).scalar_one() is None
        migrate.upgrade(engine, "0009", environment_kind=EnvironmentKind.SIMULATION)
        assert migrate.current_revision(engine) == "0009"
        with engine.connect() as connection:
            assert connection.execute(text("SELECT to_regclass(:v)"), {"v": VIEW}).scalar_one() is not None


# --- l'API lit sous tia_ui -------------------------------------------------------------------------------------


def test_api_repository_reads_every_section_under_tia_ui(db: PgTestDatabase) -> None:
    repo = api_read.PgReadRepository(db.as_role("tia_ui"))
    environment = repo.environment()
    assert environment is not None
    repo.services()
    repo.chains()
    repo.kill_switch()
    repo.latest_snapshots()
    repo.latest_clocks()
    rows = {(row.queue, row.status): row for row in repo.queue_summary()}
    assert rows["control.intents", "ready"].messages == 2
    assert rows["control.intents", "dead"].messages == 1


def test_api_integrity_shows_real_queue_counts(db: PgTestDatabase) -> None:
    clock = FixedClock(NOW)
    assembler = Assembler(
        api_read.PgReadRepository(db.as_role("tia_ui")),
        clock,
        lambda: DeclaredAccounts(Availability.NOT_DEPLOYED),
    )
    queues = assembler.integrity().queues
    assert queues.availability is Availability.AVAILABLE
    by_name = {queue.queue: queue for queue in queues.queues}
    intents = by_name["control.intents"]
    assert (intents.ready, intents.claimed, intents.dead, intents.lease_expired) == (2, 1, 1, False)
    assert set(by_name) >= set(r.QUEUES)


def test_api_transaction_is_read_only_even_for_a_role_that_could_write(db: PgTestDatabase) -> None:
    """Deuxième preuve de la lecture seule : même un rôle autorisé à écrire ne peut rien écrire par l'API."""
    repo = api_read.PgReadRepository(db.as_role("tia_ops"))
    with pytest.raises(api_read.ReadUnavailableError) as refused:
        repo._run(
            lambda c: c.execute(
                text("INSERT INTO tia.queue_messages (queue, dedup_key, body_json) VALUES ('ops.alerts', :k, '{}')"),
                {"k": "k-" + uuid.uuid4().hex},
            )
        )
    assert refused.value.sqlstate == "25006"  # read_only_sql_transaction
    assert "INSERT" not in str(refused.value)  # aucune requête dans l'erreur


def test_missing_view_reads_as_not_deployed_never_zero(pg_db: PgTestDatabase) -> None:
    with pg_db.child() as database:
        migrate.downgrade(database.engine, "0008")
        repo = api_read.PgReadRepository(database.as_role("tia_ui"))
        with pytest.raises(api_read.NotDeployedError):
            repo.queue_summary()
        queues = Assembler(repo, FixedClock(NOW), lambda: DeclaredAccounts(Availability.NOT_DEPLOYED)).integrity()
        assert queues.queues.availability is Availability.NOT_DEPLOYED
        assert queues.queues.queues == ()
