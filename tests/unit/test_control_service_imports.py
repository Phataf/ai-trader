"""Place du service de contrôle : seul à réunir ``control`` et ``cycles``, et importé par personne."""

from __future__ import annotations

import ast
import tomllib
from pathlib import Path
from typing import Any

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "traderia"
ME = "traderia.control_service"
COMPOSITION_ROOT = "traderia.runtime"  # ADR 0044 : seule à assembler le service
PACKAGES = {f"traderia.{p.name}" for p in SRC.iterdir() if (p / "__init__.py").is_file()}


def contracts() -> list[dict[str, Any]]:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    found: list[dict[str, Any]] = data["tool"]["importlinter"]["contracts"]
    assert not any(c.get("ignore_imports") for c in found)
    return found


def imports_of(package: str) -> set[str]:
    """Paquets du projet importés directement par ``package``, lus dans le code."""
    found: set[str] = set()
    for path in (SRC / package.removeprefix("traderia.")).rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module, *(f"{node.module}.{a.name}" for a in node.names)]
            found |= {".".join(n.split(".")[:2]) for n in names if n.startswith("traderia.")}
    return found - {package}


def test_the_service_never_reaches_the_connector_the_vault_the_database_or_the_ai() -> None:
    mine = [c for c in contracts() if c["source_modules"] == [ME]]
    assert len(mine) == 1 and mine[0]["type"] == "forbidden"
    allowed = {"traderia.core", "traderia.config", "traderia.observability", "traderia.control", "traderia.cycles"}
    # Le service n'importe pas la racine : c'est le contrat « Aucun paquet n'importe la racine de composition ».
    assert set(mine[0]["forbidden_modules"]) == PACKAGES - allowed - {ME, COMPOSITION_ROOT}
    assert imports_of(ME) <= allowed


def test_no_package_may_import_the_service() -> None:
    """La liste suit les paquets présents : un nouveau paquet oublié fait échouer ce test."""
    against = [c for c in contracts() if c["forbidden_modules"] == [ME]]
    assert len(against) == 1 and against[0]["type"] == "forbidden"
    assert set(against[0]["source_modules"]) == PACKAGES - {ME, COMPOSITION_ROOT}


def test_the_service_is_the_only_package_importing_both_sides() -> None:
    both = {p for p in PACKAGES if {"traderia.control", "traderia.cycles"} <= imports_of(p)}
    assert both <= {ME}
    for source, target in (("traderia.control", "traderia.cycles"), ("traderia.cycles", "traderia.control")):
        assert any(source in c["source_modules"] and target in c["forbidden_modules"] for c in contracts())


def test_the_connector_stays_the_only_one_importing_metatrader() -> None:
    only = [c for c in contracts() if c["forbidden_modules"] == ["MetaTrader5"]]
    assert len(only) == 1 and set(only[0]["source_modules"]) == PACKAGES - {"traderia.mt5"}
