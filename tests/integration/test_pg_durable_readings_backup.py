"""Journal durable des lectures (1.7.3, D6) : sauvegarde et restauration sans perte de preuve (E2 du propriétaire).

Données synthétiques seulement, base jetable ``SIMULATION`` du créneau D14 ; distinct de la sauvegarde du poste (D2).
Après ``pg_dump`` puis ``pg_restore`` dans une base neuve, chaque ligne des quatre tables est identique, octet pour
octet, les blocages sont tous là (``EVIDENCE_MISSING`` jamais levé, borne conservatrice jamais devenue perte réelle), et
les gardes tiennent toujours : ajout seul, provenance, droits, numérotation qui ne réutilise aucun numéro.
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.integration.test_pg_durable_readings import (
    ACCOUNT,
    T0,
    claim,
    commit,
    evidence_block,
    publish,
    seqs,
)
from tests.pg_support import PgTestDatabase
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db import roles as r
from traderia.storage.db.backup import backup, read_manifest, restore, sha256_file

pytestmark = pytest.mark.integration

TAKEN = datetime(2027, 3, 10, 12, 0, tzinfo=UTC)
TABLES = ("durable_reading_accounts", "durable_readings", "durable_reading_keep", "durable_blocks")
JOURNAL_TRIGGERS = (
    "durable_readings_append_only",
    "durable_readings_no_truncate",
    "durable_readings_environment",
    "durable_reading_keep_append_only",
    "durable_reading_keep_no_truncate",
    "durable_blocks_append_only",
    "durable_blocks_no_truncate",
    "durable_reading_accounts_no_delete",
    "durable_reading_accounts_no_truncate",
)


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child(kind=EnvironmentKind.SIMULATION) as database:
        yield database


type Restore = Callable[[Path], PgTestDatabase]


@pytest.fixture
def restored(pg_db: PgTestDatabase, db: PgTestDatabase) -> Iterator[Restore]:
    """Sauvegarde la base de test, la restaure dans une base neuve vue comme une base de test (rôles compris), puis
    supprime cette base après le test."""
    name = "traderia_restore_" + uuid.uuid4().hex[:10]
    copies: list[PgTestDatabase] = []

    def run(directory: Path) -> PgTestDatabase:
        made = backup(db.engine, db.tools(), db.name, directory, taken_at=TAKEN)
        assert made.sha256 == sha256_file(made.dump) == read_manifest(made.manifest)["sha256"]
        server = pg_db.server()
        try:
            restore(db.tools(), made.manifest, admin=server, into=name)
        finally:
            server.dispose()
        engine = create_engine(db.url_for_database(name), hide_parameters=True, pool_pre_ping=True)
        copy = PgTestDatabase(db.settings, db.password, name, engine)
        copies.append(copy)
        return copy

    yield run
    for copy in copies:
        copy.dispose()
    pg_db.drop_database(name)


def _rows(database: PgTestDatabase) -> dict[str, list[str]]:
    """Chaque ligne de chaque table du journal, en texte, dans un ordre stable : la preuve comparée octet pour octet."""
    out: dict[str, list[str]] = {}
    with database.engine.connect() as connection:
        for table in TABLES:
            out[table] = [
                str(row[0])
                for row in connection.execute(
                    text(f"SELECT t::text FROM tia.{table} AS t ORDER BY t::text")  # noqa: S608 - liste fermée
                )
            ]
    return out


def _digest(rows: dict[str, list[str]]) -> str:
    return hashlib.sha256("\n".join(f"{table}:{line}" for table in TABLES for line in rows[table]).encode()).hexdigest()


def _triggers(database: PgTestDatabase) -> dict[str, str]:
    with database.engine.connect() as connection:
        return {
            str(name): str(enabled)
            for name, enabled in connection.execute(
                text(
                    "SELECT t.tgname, t.tgenabled FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'tia' AND c.relname LIKE 'durable%' AND NOT t.tgisinternal"
                )
            )
        }


def _execute_rights(database: PgTestDatabase) -> dict[tuple[str, str], bool]:
    rights: dict[tuple[str, str], bool] = {}
    with database.engine.connect() as connection:
        for signature in r.READINGS_FUNCTION_GRANTS:
            for role in r.ALL_SERVICE_ROLES:
                rights[(signature, role)] = bool(
                    connection.execute(
                        text("SELECT has_function_privilege(:role, :function, 'EXECUTE')"),
                        {"role": role, "function": f"tia.{signature}"},
                    ).scalar_one()
                )
    return rights


def _populate(db: PgTestDatabase) -> None:
    """Quatre lectures, deux traitées avec un blocage de preuve manquante et un verrou sur borne conservatrice."""
    for i in range(4):
        publish(db, at=T0 + timedelta(minutes=2 * i), positions=1)
    assert claim(db)
    commit(db, 1)
    loss_lock = {
        "kind": "LOSS_LOCK",
        "first_seq": 1,
        "last_seq": 2,
        "posed_at": (T0 + timedelta(minutes=6)).isoformat(),
        "reason": "CONSERVATIVE_BOUND : borne conservatrice, jamais une perte réelle",
    }
    commit(db, 2, blocks=[evidence_block(1, 2), loss_lock], keep=[1, 2], state={"seq": 2, "lock": True})


def test_a_restored_journal_keeps_every_proof_byte_for_byte(
    db: PgTestDatabase, restored: Restore, tmp_path: Path
) -> None:
    _populate(db)
    before = _rows(db)
    assert len(before["durable_readings"]) == 4 and len(before["durable_blocks"]) == 2
    copy = restored(tmp_path / "backups")
    after = _rows(copy)
    assert after == before
    assert _digest(after) == _digest(before)


def test_after_restoration_blocks_are_all_there_and_distinct(
    db: PgTestDatabase, restored: Restore, tmp_path: Path
) -> None:
    _populate(db)
    copy = restored(tmp_path / "backups")
    with copy.engine.connect() as connection:
        kinds = [
            (str(kind), str(reason))
            for kind, reason in connection.execute(
                text("SELECT kind, reason FROM tia.durable_blocks WHERE account_ref = :a ORDER BY block_id"),
                {"a": ACCOUNT},
            )
        ]
    assert [kind for kind, _ in kinds] == ["EVIDENCE_MISSING", "LOSS_LOCK"]
    assert kinds[1][1].startswith("CONSERVATIVE_BOUND")  # jamais réécrit en perte réelle
    owner = copy.as_role(r.OWNER_ROLE)
    for statement in ("DELETE FROM tia.durable_blocks", "UPDATE tia.durable_blocks SET reason = 'levé'"):
        with pytest.raises(DBAPIError), owner.begin() as connection:
            connection.execute(text(statement))
    with copy.engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM tia.durable_blocks")).scalar_one() == 2


def test_after_restoration_the_guards_and_rights_are_identical(
    db: PgTestDatabase, restored: Restore, tmp_path: Path
) -> None:
    _populate(db)
    triggers, rights = _triggers(db), _execute_rights(db)
    assert set(JOURNAL_TRIGGERS) <= triggers.keys()
    copy = restored(tmp_path / "backups")
    assert _triggers(copy) == triggers
    assert set(_triggers(copy).values()) == {"O"}
    assert _execute_rights(copy) == rights
    with pytest.raises(DBAPIError, match="provenance XM_REAL"):
        publish(copy, origin="XM_REAL")
    with pytest.raises(DBAPIError, match="ajout seul"), copy.engine.begin() as connection:
        connection.execute(text("UPDATE tia.durable_readings SET open_positions = 0"))


def test_after_restoration_numbering_resumes_without_reuse(
    db: PgTestDatabase, restored: Restore, tmp_path: Path
) -> None:
    _populate(db)
    copy = restored(tmp_path / "backups")
    assert seqs(copy) == [1, 2, 3, 4]
    assert publish(copy, at=T0 + timedelta(minutes=10)) == 5
    assert seqs(copy) == [1, 2, 3, 4, 5]
    assert seqs(db) == [1, 2, 3, 4]  # la source n'est pas touchée
