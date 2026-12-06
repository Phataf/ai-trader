"""Le contrôle de couverture échoue dès qu'un composant critique contient du code insuffisamment couvert."""

from __future__ import annotations

import json
import runpy
from pathlib import Path
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "check_branch_coverage.py"


def run(tmp_path: Path, files: dict[str, Any]) -> int:
    report = tmp_path / "coverage.json"
    report.write_text(json.dumps({"files": files}), encoding="utf-8")
    module = runpy.run_path(str(SCRIPT))
    result: int = module["main"](["check", str(report)])
    return result


def test_pending_components_do_not_fail(tmp_path: Path) -> None:
    assert run(tmp_path, {"src/traderia/core/ids.py": {"summary": {"covered_branches": 1, "num_branches": 4}}}) == 0


@pytest.mark.parametrize("name", ["src/traderia/control/risk.py", r"src\traderia\control\risk.py"])
@pytest.mark.parametrize(("covered", "expected"), [(95, 0), (94, 1)])
def test_threshold_applies_to_control_code(tmp_path: Path, name: str, covered: int, expected: int) -> None:
    files = {name: {"summary": {"covered_branches": covered, "num_branches": 100}}}
    assert run(tmp_path, files) == expected
