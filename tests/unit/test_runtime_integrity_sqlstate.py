"""Vérification d'intégrité qui n'aboutit pas : le journal donne le code de la base, jamais son texte."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from sqlalchemy.exc import OperationalError, ProgrammingError
from structlog.testing import capture_logs

from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.runtime.simulated_facts import SimulatedIntegrity
from traderia.storage.chained_log import ChainIntegrityError
from traderia.storage.db.backup import IntegrityReport

pytestmark = pytest.mark.unit

NOW = datetime(2026, 12, 24, 13, 15, tzinfo=UTC)
TEXT = 'column "payload_sha256" of relation "alembic_version" does not exist'


class ServerError(Exception):
    sqlstate = "42703"


@pytest.mark.parametrize(
    ("error", "sqlstate"),
    [
        (ProgrammingError("SELECT 1", {}, ServerError(TEXT)), "42703"),
        (OperationalError("SELECT 1", {}, Exception(TEXT)), None),
        (ChainIntegrityError(TEXT), None),
        (OSError(TEXT), None),
    ],
    ids=["refused-by-the-server", "connection-lost", "chain", "file"],
)
@pytest.mark.parametrize("failing", ["hidden-tables", "verification"])
def test_a_check_that_fails_names_the_code_never_the_text(error: Exception, sqlstate: str | None, failing: str) -> None:
    def hidden() -> frozenset[str]:
        if failing == "hidden-tables":
            raise error
        return frozenset()

    def verify() -> IntegrityReport:
        raise error

    checked = SimulatedIntegrity(
        environment=EnvironmentKind.SIMULATION, verify=verify, hidden_tables=hidden, clock=FixedClock(NOW)
    )
    with capture_logs() as logs:
        checked.check()
    assert checked.reading() is None
    assert logs == [
        {
            "event": "runtime.integrity_unknown",
            "log_level": "error",
            "error_type": type(error).__name__,
            "sqlstate": sqlstate,
        }
    ]
