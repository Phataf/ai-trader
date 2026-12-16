"""Constantes du journal durable des lectures en base (migration à numéro provisoire, rang 3) : cohérence avec le
contrôle et avec l'inventaire des champs d'identité du compte. Hors ligne ; les preuves SQL sont dans
``tests/integration/test_pg_durable_readings.py``."""

from __future__ import annotations

import importlib
from datetime import timedelta
from pathlib import Path

import pytest

from tests.unit.test_account_identity_tables import IDENTITY_FIELDS
from traderia.control.durable.readings import MAX_UNPROCESSED_AGE
from traderia.storage.db import roles as r

pytestmark = pytest.mark.unit

MIGRATION = importlib.import_module("traderia.storage.db.migrations.versions.0015_durable_readings")


def test_the_full_journal_threshold_is_the_one_of_the_control() -> None:
    assert timedelta(hours=r.READINGS_MAX_UNPROCESSED_HOURS) == MAX_UNPROCESSED_AGE


def test_every_identity_field_of_the_inventory_is_refused_in_a_reading_body() -> None:
    assert set(r.READINGS_IDENTITY_KEYS) == IDENTITY_FIELDS


def test_the_migration_follows_the_head_and_says_its_number_is_provisional() -> None:
    assert (MIGRATION.revision, MIGRATION.down_revision) == ("0015", "0014")
    assert MIGRATION.__doc__ is not None and "provisoire" in MIGRATION.__doc__


def test_no_service_role_writes_a_journal_table_and_the_connector_does_not_read_it() -> None:
    for table in r.READINGS_TABLES:
        assert set(r.READINGS_TABLE_GRANTS[table]) == {"SELECT"}
        assert "tia_exec" not in r.READINGS_TABLE_GRANTS[table]["SELECT"]
        assert "tia_ui" not in r.READINGS_TABLE_GRANTS[table]["SELECT"]


def test_each_function_has_one_writer_and_none_lifts_a_block() -> None:
    grants = {signature.split("(")[0]: roles for signature, roles in r.READINGS_FUNCTION_GRANTS.items()}
    assert grants == {
        "publish_durable_reading": ("tia_exec",),
        "claim_durable_controller": ("tia_control",),
        "commit_durable_reading": ("tia_control",),
        "purge_durable_readings": ("tia_ops",),
    }
    assert set(grants) <= set(r.READINGS_FUNCTIONS)


def test_the_journal_leaves_the_0003_guard_only_for_a_guard_of_its_own() -> None:
    assert "durable_readings" in r.ENVIRONMENT_EXEMPT
    assert "durable_readings" not in r.ENVIRONMENT_GUARDED
    assert MIGRATION.__file__ is not None
    source = Path(MIGRATION.__file__).read_text(encoding="utf-8")
    assert (
        '"CREATE TRIGGER durable_readings_environment BEFORE INSERT ON tia.durable_readings "\n'
        '        "FOR EACH ROW EXECUTE FUNCTION tia.durable_readings_environment()"'
    ) in source
    assert MIGRATION.ENVIRONMENT_GUARD.startswith("CREATE FUNCTION tia.durable_readings_environment()")
