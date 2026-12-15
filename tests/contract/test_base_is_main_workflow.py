"""Contrôle informatif `base-is-main` (V13-g) : déclencheurs, permissions nulles, règle et indépendance."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"


def _load(name: str) -> dict[Any, Any]:
    data = yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def _triggers(workflow: dict[Any, Any]) -> Any:
    # PyYAML lit la clé « on » comme le booléen True (YAML 1.1).
    return workflow.get("on", workflow.get(True))


def test_runs_on_every_event_that_can_change_the_base_or_the_draft_state() -> None:
    triggers = _triggers(_load("base-is-main.yml"))
    assert set(triggers) == {"pull_request"}
    assert set(triggers["pull_request"]["types"]) == {
        "opened",
        "reopened",
        "synchronize",
        "edited",
        "ready_for_review",
        "converted_to_draft",
    }


def test_has_no_permission_no_secret_no_action() -> None:
    workflow = _load("base-is-main.yml")
    assert workflow["permissions"] == {}
    text = (WORKFLOWS / "base-is-main.yml").read_text(encoding="utf-8")
    assert "secrets." not in text
    assert "uses:" not in text


def test_fails_only_a_ready_pr_whose_base_is_not_main() -> None:
    job = _load("base-is-main.yml")["jobs"]["base-is-main"]
    (step,) = job["steps"]
    assert step["env"] == {
        "BASE_REF": "${{ github.event.pull_request.base.ref }}",
        "IS_DRAFT": "${{ github.event.pull_request.draft }}",
    }
    script = step["run"]
    # L'expression de base n'est jamais injectée dans le script, seulement passée par l'environnement.
    assert "${{" not in script
    main_ok = script.index('if [ "$BASE_REF" = "main" ]')
    draft_warns = script.index('if [ "$IS_DRAFT" = "true" ]')
    fails = script.rindex("exit 1")
    assert main_ok < draft_warns < fails
    assert "::warning" in script[draft_warns:fails]
    assert "::error" in script[fails - 300 : fails]


def test_required_ci_is_unchanged_and_independent() -> None:
    ci = _load("ci.yml")
    assert set(ci["jobs"]) == {"quality", "integration-pg", "secrets-scan", "ui"}
    assert "base-is-main" not in (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
