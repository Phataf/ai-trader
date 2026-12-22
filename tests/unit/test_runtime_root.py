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


def _numeric(node: ast.AST) -> bool:
    """Littéral numérique, signé ou non, ou ``Decimal("…")`` d'un littéral : la forme d'un seuil."""
    if isinstance(node, ast.UnaryOp):
        return _numeric(node.operand)
    if isinstance(node, ast.Constant):
        return isinstance(node.value, int | float) and not isinstance(node.value, bool)
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id in {"Decimal", "D"}
        and len(node.args) == 1
        and isinstance(node.args[0], ast.Constant)
    )


def _thresholds(tree: ast.Module) -> list[int]:
    """Lignes d'un nom de module lié à un nombre, ou d'une comparaison à un nombre."""
    found = [
        s.lineno
        for s in tree.body
        if isinstance(s, ast.Assign | ast.AnnAssign) and s.value is not None and _numeric(s.value)
    ]
    found += [
        n.lineno
        for n in ast.walk(tree)
        if isinstance(n, ast.Compare) and any(_numeric(side) for side in (n.left, *n.comparators))
    ]
    return found


def test_the_root_defines_no_threshold_and_no_rule() -> None:
    """ADR 0044, § 4 : adaptateurs seulement. Un seuil, un âge ou un refus vit dans ``control`` ou
    ``control_service``. Garde levée à la première PR d'adaptateurs (4.17a), avec l'accord de la coordination ; elle
    remplace celle du paquet vide."""
    package = SRC / "runtime"
    sources = sorted(p for p in package.rglob("*.py") if "__pycache__" not in p.parts)
    assert len(sources) > 1
    for path in sources:
        assert _thresholds(ast.parse(path.read_text(encoding="utf-8"))) == [], path.name


@pytest.mark.parametrize(
    ("source", "caught"),
    [
        ("LIMIT = 60\n", True),
        ("LIMIT: Final = -1.5\n", True),
        ('LIMIT = Decimal("0.5")\n', True),
        ("def f(x):\n    return x > 3\n", True),
        ('NAME = "texte"\n', False),
        ("FLAG = True\n", False),
        ("def f(x):\n    return x is None\n", False),
    ],
)
def test_the_threshold_guard_sees_what_it_must(source: str, caught: bool) -> None:
    assert bool(_thresholds(ast.parse(source))) is caught


def test_one_entry_point_launches_the_root_and_no_other() -> None:
    """ADR 0044, § 3 : le service simulé seulement ; ``test_runtime_entry_point.py`` prouve qu'il n'ouvre que lui."""
    scripts: dict[str, str] = pyproject()["project"]["scripts"]
    assert {name: target for name, target in scripts.items() if target.split(":")[0].startswith(ME)} == {
        "traderia-runtime": "traderia.runtime.entry_point:main"
    }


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
