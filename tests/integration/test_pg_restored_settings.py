"""Une base restaurée garde les réglages attachés à la base d'origine : délais des rôles et lecture seule par défaut.

``pg_restore`` les a dans la copie, mais ne les pose qu'en recréant l'ancien nom. Bases jetables seulement.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from tests.pg_support import PgTestDatabase
from traderia.storage.db import roles as r
from traderia.storage.db.backup import BackupError, backup, read_manifest, restore, sha256_file
from traderia.storage.db.settings import url_for

pytestmark = pytest.mark.integration

TAKEN = datetime(2026, 12, 23, 18, 0, tzinfo=UTC)
ROLE_SETTINGS = {
    "tia_lab": r.LAB_ROLE_TIMEOUTS,
    "tia_models": r.MODEL_ROLE_TIMEOUTS,
    "tia_sources": r.SOURCES_ROLE_TIMEOUTS,
    r.UI_ROLE: r.UI_ROLE_SETTINGS,
}

type Settings = set[tuple[str, str]]


@dataclass(frozen=True)
class Restoration:
    """Sauvegarde la base et la restaure sous ``name``, à la demande."""

    server: PgTestDatabase
    source: PgTestDatabase
    name: str

    def run(self, directory: Path, *, cut: int = 0) -> str:
        """``cut`` : octets perdus à la fin de la copie, dont l'empreinte est pourtant juste."""
        source = self.source
        made = backup(source.engine, source.tools(), source.name, directory, taken_at=TAKEN)
        if cut:
            made.dump.write_bytes(made.dump.read_bytes()[:-cut])
            body = read_manifest(made.manifest) | {"sha256": sha256_file(made.dump)}
            made.manifest.write_text(json.dumps(body), encoding="utf-8")
        admin = self.server.server()
        try:
            restore(source.tools(), made.manifest, admin=admin, into=self.name)
        finally:
            admin.dispose()
        return self.name


@pytest.fixture
def db(pg_db: PgTestDatabase) -> Iterator[PgTestDatabase]:
    with pg_db.child() as child:
        yield child


@pytest.fixture
def restored(pg_db: PgTestDatabase, db: PgTestDatabase) -> Iterator[Restoration]:
    made = Restoration(pg_db, db, "traderia_restore_" + uuid.uuid4().hex[:10])
    yield made
    pg_db.drop_database(made.name)


@pytest.fixture
def visitor(pg_db: PgTestDatabase) -> Iterator[str]:
    """Rôle jetable qui peut se connecter : les vrais rôles ne sont pas touchés."""
    name = "traderia_visitor_" + uuid.uuid4().hex[:10]
    server = pg_db.server()
    try:
        with server.connect() as connection:
            connection.execute(text(f"CREATE ROLE {name} LOGIN"))
        yield name
        with server.connect() as connection:
            connection.execute(text(f"DROP ROLE {name}"))
    finally:
        server.dispose()


def change(db: PgTestDatabase, statement: str) -> None:
    with db.engine.begin() as connection:
        connection.execute(text(statement))


def attached(engine: Engine, database: str) -> Settings:
    """Réglages attachés à une base : rôle (vide pour tous) et ``nom=valeur``."""
    with engine.connect() as connection:
        rows = connection.execute(
            text(
                "SELECT coalesce(o.rolname, ''), unnest(s.setconfig) FROM pg_db_role_setting AS s "
                "JOIN pg_database AS d ON d.oid = s.setdatabase LEFT JOIN pg_roles AS o ON o.oid = s.setrole "
                "WHERE d.datname = :database"
            ),
            {"database": database},
        )
        return {(str(role), str(setting)) for role, setting in rows}


def exists(engine: Engine, database: str) -> bool:
    with engine.connect() as connection:
        found = connection.execute(text("SELECT 1 FROM pg_database WHERE datname = :name"), {"name": database})
        return found.first() is not None


def test_a_restored_database_keeps_the_settings_of_its_roles(
    db: PgTestDatabase, restored: Restoration, tmp_path: Path
) -> None:
    expected = {(role, f"{name}={value}") for role, found in ROLE_SETTINGS.items() for name, value in found.items()}
    assert len(expected) == 11 and attached(db.engine, db.name) == expected
    name = restored.run(tmp_path)
    assert attached(db.engine, name) == expected
    assert attached(db.engine, db.name) == expected  # la source ne change pas


def test_settings_changed_by_hand_are_kept_as_they_were(
    db: PgTestDatabase, restored: Restoration, visitor: str, tmp_path: Path
) -> None:
    """La copie fait foi, pas les valeurs du code ; un réglage de toute la base, posé par l'administrateur, compte."""
    change(db, f"ALTER ROLE tia_lab IN DATABASE \"{db.name}\" SET statement_timeout = '45s'")
    change(db, f'ALTER ROLE tia_ui IN DATABASE "{db.name}" RESET statement_timeout')
    change(db, f"ALTER DATABASE \"{db.name}\" SET idle_in_transaction_session_timeout = '60s'")
    change(db, f"ALTER ROLE {visitor} IN DATABASE \"{db.name}\" SET application_name = 'it''s 100 % kept'")
    change(db, f'ALTER ROLE {visitor} IN DATABASE "{db.name}" SET search_path = tia, public')
    before = attached(db.engine, db.name)
    assert {("tia_lab", "statement_timeout=45s"), ("", "idle_in_transaction_session_timeout=60s")} <= before
    assert (visitor, "application_name=it's 100 % kept") in before
    assert attached(db.engine, restored.run(tmp_path)) == before


def test_a_role_that_reads_only_by_default_still_does_in_the_restored_database(
    db: PgTestDatabase, restored: Restoration, visitor: str, tmp_path: Path
) -> None:
    """Une vraie connexion : ces réglages s'appliquent à l'ouverture de la session, jamais par ``SET ROLE``."""
    change(db, f'ALTER ROLE {visitor} IN DATABASE "{db.name}" SET default_transaction_read_only = on')
    name = restored.run(tmp_path)
    engine = create_engine(url_for(db.settings, visitor, None, database=name), poolclass=NullPool)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT session_user")).scalar_one() == visitor
        with pytest.raises(DBAPIError, match="read-only transaction"):
            connection.execute(text("CREATE TEMPORARY TABLE nothing (x int)"))


def test_a_property_the_program_does_not_know_refuses_before_any_database_exists(
    db: PgTestDatabase, restored: Restoration, tmp_path: Path
) -> None:
    change(db, f'ALTER DATABASE "{db.name}" CONNECTION LIMIT 7')
    with pytest.raises(BackupError, match="non compris"):
        restored.run(tmp_path)
    assert not exists(db.engine, restored.name)


def test_a_copy_cut_in_its_data_leaves_an_empty_database_that_is_never_filled_again(
    db: PgTestDatabase, restored: Restoration, tmp_path: Path
) -> None:
    """Le début de la copie se lit, donc la base est créée ; les données manquent. Une seule transaction : rien de
    partiel, et jamais une seconde restauration par-dessus une base existante."""
    with pytest.raises(BackupError, match="pg_restore"):
        restored.run(tmp_path / "cut", cut=20)
    assert exists(db.engine, restored.name)
    engine = create_engine(db.url_for_database(restored.name), poolclass=NullPool)
    with engine.connect() as connection:
        assert connection.execute(text("SELECT count(*) FROM pg_namespace WHERE nspname = 'tia'")).scalar_one() == 0
    with pytest.raises(BackupError, match="existe déjà"):
        restored.run(tmp_path / "whole")


def test_no_right_is_attached_to_the_database_itself(db: PgTestDatabase) -> None:
    """Un droit posé sur la base (``GRANT … ON DATABASE``) se perdrait aussi. Aucune migration n'en pose."""
    with db.engine.connect() as connection:
        rights = connection.execute(text("SELECT datacl FROM pg_database WHERE datname = current_database()"))
        assert rights.scalar_one() is None
