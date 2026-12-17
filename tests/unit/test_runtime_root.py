"""Racine de composition ``traderia.runtime`` (ADR 0044) : paquet vide et contrats qui la gardent dès son entrée."""

from __future__ import annotations

import ast
import tomllib
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "traderia"
ME = "traderia.runtime"
PACKAGES = {f"traderia.{p.name}" for p in SRC.iterdir() if (p / "__init__.py").is_file()}
AI_AND_INTERFACE = {
    "traderia.agent",
    "traderia.lab",
    "traderia.models_gateway",
    "traderia.sources",
    "traderia.strategies",
    "traderia.api",
}


def pyproject() -> dict[str, Any]:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


def contracts() -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = pyproject()["tool"]["importlinter"]["contracts"]
    assert not any(c.get("ignore_imports") for c in found)
    return found


def test_the_root_package_exists() -> None:
    """import-linter refuse un contrat qui nomme un module absent : le paquet existe dès l'ADR."""
    assert ME in PACKAGES


def test_the_root_holds_only_a_docstring() -> None:
    """Garde levée seulement par la première PR d'adaptateurs, avec l'accord de la coordination."""
    package = SRC / "runtime"
    files = sorted(p.relative_to(package).as_posix() for p in package.rglob("*") if "__pycache__" not in p.parts)
    assert files == ["__init__.py"]
    body = ast.parse((package / "__init__.py").read_text(encoding="utf-8")).body
    assert len(body) == 1
    (only,) = body
    assert isinstance(only, ast.Expr)
    assert isinstance(only.value, ast.Constant) and isinstance(only.value.value, str)


def test_no_entry_point_launches_the_root_yet() -> None:
    scripts: dict[str, str] = pyproject()["project"].get("scripts", {})
    assert not [target for target in scripts.values() if target.split(":")[0].startswith(ME)]


def test_no_package_may_import_the_root() -> None:
    """La liste suit les paquets présents : un nouveau paquet oublié fait échouer ce test."""
    against = [c for c in contracts() if c["forbidden_modules"] == [ME]]
    assert len(against) == 1 and against[0]["type"] == "forbidden"
    assert set(against[0]["source_modules"]) == PACKAGES - {ME}


def test_the_root_never_reaches_the_ai_or_the_interface() -> None:
    mine = [c for c in contracts() if c["source_modules"] == [ME]]
    assert len(mine) == 1 and mine[0]["type"] == "forbidden"
    assert set(mine[0]["forbidden_modules"]) == AI_AND_INTERFACE


def test_the_root_neither_imports_metatrader_nor_reads_the_vault() -> None:
    metatrader = [c for c in contracts() if c["forbidden_modules"] == ["MetaTrader5"]]
    vault = [c for c in contracts() if c["forbidden_modules"] == ["traderia.vault"]]
    assert len(metatrader) == 1 and ME in metatrader[0]["source_modules"]
    assert len(vault) == 1 and ME in vault[0]["source_modules"]
