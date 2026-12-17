"""Ouverture du rôle d'écriture du registre des dépenses (E5d, V25) : toute ouverture commence par la fermeture
complète, fin des sessions comprise, pour qu'une session d'une ouverture précédente ne reprenne jamais ses
écritures. Elle exige une échéance finie et future. Sans base de données."""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import pytest

from traderia.storage.db import roles as r

pytestmark = pytest.mark.unit

VERSIONS = Path(__file__).parents[2] / "src" / "traderia" / "storage" / "db" / "migrations" / "versions"
NOW = datetime(2027, 3, 10, 8, 0, tzinfo=UTC)


def _load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"migration_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


(MIGRATION_PATH,) = VERSIONS.glob("*_ai_spend_register.py")
MIGRATION = _load(MIGRATION_PATH)


def test_an_opening_first_closes_everything_then_grants_login_until_the_deadline() -> None:
    statements = MIGRATION.writer_open_statements(NOW + timedelta(minutes=30), now=NOW)
    closing = MIGRATION.writer_close_statements()
    assert statements[: len(closing)] == closing  # fin de toute session du rôle avant la connexion
    assert statements[len(closing) :] == (f"ALTER ROLE {r.SPEND_WRITER} LOGIN VALID UNTIL '2027-03-10T08:30:00+00:00'",)


def test_an_opening_never_sets_a_password() -> None:
    opening = MIGRATION.writer_open_statements(NOW + timedelta(minutes=30), now=NOW)[-1]
    assert "PASSWORD" not in opening.upper()


def test_the_deadline_is_written_in_utc() -> None:
    paris = timezone(timedelta(hours=1))
    opening = MIGRATION.writer_open_statements(datetime(2027, 3, 10, 9, 30, tzinfo=paris), now=NOW)[-1]
    assert opening.endswith("VALID UNTIL '2027-03-10T08:30:00+00:00'")


def test_the_role_name_is_a_parameter_for_the_tests() -> None:
    statements = MIGRATION.writer_open_statements(NOW + timedelta(minutes=5), now=NOW, role="tia_spend_admin_essai")
    assert statements == (
        *MIGRATION.writer_close_statements("tia_spend_admin_essai"),
        "ALTER ROLE tia_spend_admin_essai LOGIN VALID UNTIL '2027-03-10T08:05:00+00:00'",
    )


@pytest.mark.parametrize(
    "until",
    [
        None,
        "infinity",
        "2027-03-10T08:30:00+00:00",
        datetime(2027, 3, 10, 8, 30),  # sans fuseau  # noqa: DTZ001 - cas refusé
        NOW,
        NOW - timedelta(seconds=1),
    ],
    ids=["absent", "infinity", "text", "naive", "now", "past"],
)
def test_an_opening_without_a_finite_future_deadline_is_refused(until: Any) -> None:
    with pytest.raises(ValueError, match="échéance"):
        MIGRATION.writer_open_statements(cast("datetime", until), now=NOW)


def test_a_naive_clock_is_refused() -> None:
    with pytest.raises(ValueError, match="horloge"):
        MIGRATION.writer_open_statements(NOW + timedelta(minutes=5), now=datetime(2027, 3, 10, 8, 0))  # noqa: DTZ001
