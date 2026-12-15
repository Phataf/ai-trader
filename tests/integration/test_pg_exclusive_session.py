"""Une seule session de tests PostgreSQL à la fois par serveur : la seconde s'arrête aussitôt, sans base créée."""

from __future__ import annotations

import subprocess
import sys
import uuid

import pytest
from sqlalchemy import text

from tests.pg_support import REPO, SESSION_LOCK, PgTestDatabase, ServerBusyError, ServerClaim

pytestmark = pytest.mark.integration


def databases(db: PgTestDatabase) -> set[str]:
    server = db.server()
    try:
        with server.connect() as connection:
            return set(connection.execute(text("SELECT datname FROM pg_database")).scalars())
    finally:
        server.dispose()


def test_a_second_claim_is_refused_at_once_and_names_the_holder(pg_db: PgTestDatabase) -> None:
    with pytest.raises(ServerBusyError, match=rf"{REPO.name} pid=\d+"):
        ServerClaim(pg_db.server(), SESSION_LOCK)


def test_the_server_gives_the_claim_back_with_the_connection(pg_db: PgTestDatabase) -> None:
    key = f"traderia:test-{uuid.uuid4().hex}"
    first = ServerClaim(pg_db.server(), key)
    with pytest.raises(ServerBusyError):
        ServerClaim(pg_db.server(), key)
    first.close()
    ServerClaim(pg_db.server(), key).close()


def test_a_second_pytest_session_stops_before_its_first_test(pg_db: PgTestDatabase) -> None:
    before = databases(pg_db)
    target = f"{__file__}::test_a_second_claim_is_refused_at_once_and_names_the_holder"
    result = subprocess.run(  # noqa: S603 - interpréteur courant, arguments fixes
        [sys.executable, "-m", "pytest", target, "-q", "-p", "no:cacheprovider"],
        cwd=REPO,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
        check=False,
    )
    assert result.returncode == pytest.ExitCode.TESTS_FAILED
    assert "une autre session de tests PostgreSQL est en cours" in result.stdout + result.stderr
    assert " passed" not in result.stdout and " skipped" not in result.stdout
    assert databases(pg_db) == before
