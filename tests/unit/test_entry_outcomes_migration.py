"""Migration de la preuve d'audit, lue sans base : ce qu'elle ajoute à ``tia.move_command``, et rien de plus.

La fonction est réécrite entière. Une règle perdue en route ne se verrait pas à la relecture : ici, le corps nouveau,
privé des deux conditions ajoutées, doit être **exactement** celui de la migration précédente.
"""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from types import ModuleType

import pytest

from tests.entry_proof_support import ACTIONS
from traderia.storage.db import roles as r
from traderia.storage.db.command_journal import CommandMoveRefusedError, MoveRefusal, nothing_was_written
from traderia.storage.db.entry_outcomes import EntryOutcome, OutcomeRefusal

pytestmark = pytest.mark.unit

MIGRATIONS = Path(__file__).resolve().parents[2] / "src/traderia/storage/db/migrations"
ADDED = (MoveRefusal.OPENING_NOT_AUDITED, MoveRefusal.INTENT_WITHOUT_OUTCOME)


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
    return loaded("*/*entry_outcomes.py")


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
    return body


def replaced(body: str) -> str:
    return body.replace("CREATE FUNCTION tia.move_command(", "CREATE OR REPLACE FUNCTION tia.move_command(", 1)


def test_the_former_body_is_the_last_one_written(migration: ModuleType) -> None:
    """Une migration arrivée avant celle-ci perdrait sinon sa règle, sans aucune erreur."""
    assert last_writer_before(migration) == migration.FORMER


def test_the_new_body_is_the_former_one_with_two_conditions(migration: ModuleType, previous: str) -> None:
    assert migration.MOVE.count(migration.CONDITIONS) == 1
    assert migration.MOVE.replace(migration.CONDITIONS, "", 1) == replaced(previous)


def test_going_down_restores_the_former_body_exactly(migration: ModuleType, previous: str) -> None:
    assert replaced(previous) == migration.FORMER_MOVE


def test_both_conditions_concern_an_entry_that_leaves_and_nothing_else(migration: ModuleType) -> None:
    starts = re.findall(r"^\s*IF (.*?)(?: AND| THEN)", migration.CONDITIONS, flags=re.MULTILINE)
    assert starts == ["entry_leaves", "entry_leaves"]
    for refusal in ADDED:
        assert migration.CONDITIONS.count(f"'{r.COMMAND_JOURNAL_REFUSALS[refusal.value]}'") == 1


def test_the_conditions_come_after_the_known_move_and_before_the_writing(migration: ModuleType) -> None:
    """Une réponse perdue se retrouve d'abord : sinon un envoi déjà écrit reviendrait comme un refus certain."""
    body: str = migration.MOVE
    known, added = body.index("IF known.transition_id IS NOT NULL"), body.index(migration.CONDITIONS)
    assert known < added < body.index("INSERT INTO tia.command_transitions AS t")
    assert body.index("pg_advisory_xact_lock") < known


@pytest.mark.parametrize("refusal", ADDED)
def test_these_refusals_prove_that_nothing_was_written(refusal: MoveRefusal) -> None:
    assert nothing_was_written(CommandMoveRefusedError(refusal))


def test_every_code_is_known_on_both_sides(migration: ModuleType) -> None:
    assert set(r.ENTRY_OUTCOME_REFUSALS) == {refusal.value for refusal in OutcomeRefusal}
    states = [*r.COMMAND_JOURNAL_REFUSALS.values(), *r.ENTRY_OUTCOME_REFUSALS.values()]
    assert len(states) == len(set(states))
    for state in r.ENTRY_OUTCOME_REFUSALS.values():
        assert f"'{state}'" in migration.RECORD


def test_the_base_and_the_control_name_the_same_events() -> None:
    assert dict(r.ENTRY_OUTCOME_ACTIONS) == {outcome.value: action for outcome, action in ACTIONS.items()}
    assert set(r.ENTRY_OUTCOME_ACTIONS) == {outcome.value for outcome in EntryOutcome}


def test_the_table_accepts_exactly_these_outcomes(migration: ModuleType) -> None:
    listed = re.search(r"outcome IN \(([^)]*)\)", migration.TABLE)
    assert listed is not None
    assert set(re.findall(r"'([A-Z_]+)'", listed.group(1))) == {outcome.value for outcome in EntryOutcome}
