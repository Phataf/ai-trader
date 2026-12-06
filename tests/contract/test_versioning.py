"""Cohérence des versions : paquet, pyproject et journal des modifications."""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

import traderia

ROOT = Path(__file__).resolve().parents[2]


def test_package_and_pyproject_versions_match() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["version"] == traderia.__version__


def test_latest_released_changelog_entry_is_the_package_version() -> None:
    text = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    released = re.findall(r"^## (\d+\.\d+\.\d+) ", text, flags=re.MULTILINE)
    assert released, "aucune version publiée dans CHANGELOG.md"
    assert released[0] == traderia.__version__


def test_ruff_version_is_the_same_in_lock_and_pre_commit() -> None:
    lock = (ROOT / "uv.lock").read_text(encoding="utf-8")
    locked = re.search(r'name = "ruff"\nversion = "([^"]+)"', lock)
    hooks = (ROOT / ".pre-commit-config.yaml").read_text(encoding="utf-8")
    hooked = re.search(r"ruff-pre-commit\n\s+rev: v([0-9.]+)", hooks)
    assert locked and hooked and locked.group(1) == hooked.group(1)


def test_ci_actions_are_pinned_by_commit_and_sync_is_locked() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    uses = re.findall(r"uses: ([^\s]+)", ci)
    assert uses and all(re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", u) for u in uses)
    assert "uv sync --locked" in ci
