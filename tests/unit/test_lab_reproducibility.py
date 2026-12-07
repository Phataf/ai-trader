"""Reproductibilité (jalon 2.2) : empreintes d'une exécution et vérification d'un rejeu à l'identique."""

from __future__ import annotations

import subprocess
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from tests.contract.test_lab_contracts import REPRO, T0, result_data, spec_data
from traderia.core.contracts.lab import ExperimentResult, ExperimentSpec
from traderia.lab.registry import LabRegistryError
from traderia.lab.registry.reproducibility import (
    git_state,
    replay_check,
    reproducibility_record,
    result_fingerprint,
)


def result(**over: Any) -> ExperimentResult:
    return ExperimentResult.model_validate(result_data(**over))


def test_identity_dates_and_free_text_do_not_change_the_fingerprint() -> None:
    first = result()
    again = first.model_copy(
        update={"result_id": uuid4(), "completed_at": T0 + timedelta(days=1), "analysis": "autre lecture"}
    )
    assert result_fingerprint(first) == result_fingerprint(again)
    assert result_fingerprint(first) != result_fingerprint(first.model_copy(update={"p_value": 0.7100001}))


def test_an_identical_replay_matches_and_a_different_one_lists_its_differences() -> None:
    original = result()
    again = original.model_copy(update={"result_id": uuid4()})
    same = replay_check(original, again, check_id=uuid4(), checked_at=T0)
    assert same.matched and same.differences == ()
    drift = replay_check(original, again.model_copy(update={"n_observations": 181}), check_id=uuid4(), checked_at=T0)
    assert not drift.matched
    assert [d.split(" :")[0] for d in drift.differences] == ["n_observations"]


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"seed": 1}, "graine"),
        ({"spec_sha256": "b" * 64}, "spécification"),
        ({"dataset_sha256s": ("c" * 64,)}, "absents"),
    ],
)
def test_a_replay_uses_the_same_spec_seed_and_data(changes: dict[str, Any], message: str) -> None:
    replayed = result(reproducibility={**REPRO, **changes})
    with pytest.raises(LabRegistryError, match=message):
        replay_check(result(), replayed, check_id=uuid4(), checked_at=T0)


def test_the_record_names_the_commit_the_tree_state_and_the_environment(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(  # noqa: S603
            ["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],  # noqa: S607
            check=True,
            capture_output=True,
        )

    git("init", "-q")
    (tmp_path / "uv.lock").write_text("version = 1\n", encoding="utf-8")
    git("add", "uv.lock")
    git("commit", "-q", "-m", "lock")
    spec = ExperimentSpec.model_validate(spec_data())
    record = reproducibility_record(spec, repository=tmp_path, config={"k": 1.5}, dataset_sha256s=["b" * 64, "a" * 64])
    assert record.code_ref == git_state(tmp_path).commit and record.code_dirty is False
    assert record.dataset_sha256s == ("a" * 64, "b" * 64) and record.seed == spec.seed
    (tmp_path / "scratch.txt").write_text("x", encoding="utf-8")
    assert git_state(tmp_path).dirty
    other = reproducibility_record(spec, repository=tmp_path, config={"k": 1.5}, dataset_sha256s=[])
    assert other.environment_sha256 == record.environment_sha256 and other.code_dirty
