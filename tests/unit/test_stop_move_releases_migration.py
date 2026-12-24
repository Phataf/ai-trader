"""Migration de la levée d'un déplacement de stop, lue sans base (ADR 0048, amendement 1, § 3).

``tia.move_command`` est réécrite entière : une règle perdue en route ne se verrait pas à la relecture. Ici, le corps
nouveau, où la condition changée est remise comme avant, doit être **exactement** celui de la migration précédente.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from types import ModuleType

import pytest

from traderia.control.absence import GONE_MIN_SECONDS
from traderia.mt5.attested_positions import MIN_GAP_SECONDS
from traderia.storage.db import roles as r
from traderia.storage.db.stop_move_releases import ReleaseRefusal

pytestmark = pytest.mark.unit

MIGRATIONS = Path(__file__).resolve().parents[2] / "src/traderia/storage/db/migrations"
CREATED, REPLACED = "CREATE FUNCTION tia.move_command(", "CREATE OR REPLACE FUNCTION tia.move_command("


def loaded(pattern: str) -> ModuleType:
    [path] = MIGRATIONS.glob(pattern)
    spec = importlib.util.spec_from_file_location("migration_sous_essai", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def migration() -> ModuleType:
    return loaded("*/*stop_move_releases.py")


def last_writer_before(migration: ModuleType) -> str:
    """La dernière migration qui écrit ``tia.move_command``, hors celle-ci et celles qui la suivent."""
    mine = Path(str(migration.__file__))
    writers = [
        path.name
        for path in sorted((MIGRATIONS / "versions").glob("0*.py"))
        if (mine.parent.name == "pending" or path.name < mine.name)
        and "FUNCTION tia.move_command(" in path.read_text("utf-8")
    ]
    return writers[-1]


@pytest.fixture(scope="module")
def previous(migration: ModuleType) -> str:
    body: str = loaded(f"versions/{last_writer_before(migration)}").MOVE
    return body.replace(CREATED, REPLACED, 1)


def test_the_former_body_is_the_last_one_written(migration: ModuleType) -> None:
    """Une migration arrivée avant celle-ci perdrait sinon sa règle, sans aucune erreur."""
    assert last_writer_before(migration) == migration.FORMER


def test_the_new_body_changes_one_condition_and_nothing_else(migration: ModuleType, previous: str) -> None:
    assert previous.count(migration.BLOCKING) == 1
    assert migration.MOVE.count(migration.BLOCKING_UNLESS_RELEASED) == 1
    assert migration.MOVE.replace(migration.BLOCKING_UNLESS_RELEASED, migration.BLOCKING, 1) == previous


def test_going_down_restores_the_former_body_exactly(migration: ModuleType, previous: str) -> None:
    assert previous == migration.FORMER_MOVE


def test_only_an_unknown_command_can_be_released(migration: ModuleType) -> None:
    changed: str = migration.BLOCKING_UNLESS_RELEASED
    assert "t.after_status = 'SENDING'" in changed
    assert re.search(r"t\.after_status = 'UNKNOWN' AND NOT EXISTS \(\s*SELECT 1 FROM tia\.stop_move_releases", changed)
    assert "s.command_id = h.command_id" in changed


def test_every_refusal_is_known_on_both_sides(migration: ModuleType) -> None:
    assert set(r.STOP_MOVE_RELEASE_REFUSALS) == {refusal.value for refusal in ReleaseRefusal}
    states = [*r.COMMAND_JOURNAL_REFUSALS.values(), *r.STOP_MOVE_RELEASE_REFUSALS.values()]
    assert len(states) == len(set(states))
    for state in r.STOP_MOVE_RELEASE_REFUSALS.values():
        assert f"'{state}'" in migration.RELEASE


def test_the_base_and_the_connector_count_the_same_seconds(migration: ModuleType) -> None:
    assert MIN_GAP_SECONDS == GONE_MIN_SECONDS == r.RELEASE_MIN_GAP_SECONDS
    assert r.RELEASE_CLOCK_TOLERANCE_SECONDS == 5
    for body in (migration.TABLE, migration.RELEASE):
        assert f"make_interval(secs => {r.RELEASE_MIN_GAP_SECONDS})" in body
    assert f"make_interval(secs => {r.RELEASE_CLOCK_TOLERANCE_SECONDS})" in migration.RELEASE


def test_the_table_names_no_account_number_and_no_server(migration: ModuleType) -> None:
    columns = set(re.findall(r"^\s+([a-z_]+) (?:uuid|text|bigint|timestamptz)\b", migration.TABLE, flags=re.MULTILINE))
    assert {"command_id", "account_ref", "position_ticket", "session_epoch", "process_id", "generation"} <= columns
    assert not columns & {"login", "server", "account_number"}


def test_the_connector_alone_writes_and_no_role_reads_beyond_the_list(migration: ModuleType) -> None:
    assert r.STOP_MOVE_RELEASE_READERS == ("tia_exec", "tia_control")
    assert migration.CALLERS == ("tia_exec",)


def test_the_tickets_of_a_position_are_written_by_the_signer_alone_and_only_when_they_differ(
    migration: ModuleType,
) -> None:
    assert (r.POSITION_TICKETS_TABLE, r.POSITION_TICKETS_WRITER) == ("position_tickets", "tia_control")
    assert "PRIMARY KEY (account_ref, position_ticket, position_identifier)" in migration.POSITION_TICKETS
    assert r.POSITION_TICKETS_WRITTEN == ("account_ref", "position_ticket", "position_identifier")
    assert set(r.POSITION_TICKETS_READERS) == {"tia_control", "tia_exec"}
    assert "CHECK (position_ticket <> position_identifier)" in migration.POSITION_TICKETS
    for name in ("login", "server", "account_number"):
        assert name not in migration.POSITION_TICKETS
    assert "NEW.data_origin := CASE tia.environment_kind()" in migration.POSITION_TICKETS_GUARD  # jamais l'appelant


def test_the_table_has_its_own_environment_guard(migration: ModuleType) -> None:
    """La garde commune lit ``payload``, que cette table n'a pas."""
    guard: str = migration.ENVIRONMENT_GUARD
    assert guard.startswith(f"CREATE FUNCTION tia.{migration.GUARD_NAME}() RETURNS trigger")
    assert "environment = 'OPERATIONAL' AND NEW.data_origin <> 'XM_DEMO'" in guard
    assert "environment = 'SIMULATION' AND NEW.data_origin <> 'SIMULATED'" in guard
    assert "environment IS NULL" in guard
