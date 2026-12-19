"""Inventaire des écrivains de ``lab.data_exposures`` (texte du propriétaire du 2026-12-18).

La garde contre la réutilisation d'un lot d'exposition est une **garde applicative** : elle vit dans le code des
registres (``check_session_exposures``), pas dans la base. Tant que sa garde en base n'existe pas (migration, après
D11), seul un écrivain relu peut insérer une exposition. Ce test fige la liste :

- les modules de ``src/`` (migrations exclues) qui nomment la table ;
- parmi eux, ceux qui y écrivent (``INSERT``, ``UPDATE``, ``DELETE``, ``insert_row`` ou une table ORM) ;
- dans ``PgLabRegistry``, les méthodes qui y écrivent, chacune derrière la garde.

Un nouvel écrivain fait échouer ce test jusqu'à sa relecture : passe-t-il par ``check_exposure`` ou
``check_session_exposures`` ?
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Final

SRC: Final = Path(__file__).resolve().parents[2] / "src" / "traderia"
REPOSITORY: Final = SRC.parents[1]
TABLE: Final = "data_exposures"
STORE: Final = "lab/registry/store.py"

# Relu le 2026-12-18 : le registre du laboratoire écrit ; roles.py nomme la table dans les droits du rôle tia_lab.
REVIEWED_NAMING: Final = frozenset({STORE, "storage/db/roles.py"})
REVIEWED_WRITERS: Final = frozenset({STORE})
# Chaque écriture passe par la garde : check_exposure (exposition isolée) ou check_session_exposures (séance).
REVIEWED_WRITING_METHODS: Final = {
    "record_exposure": "check_exposure",
    "record_session_exposures": "check_session_exposures",
}

_SQL_WRITE: Final = re.compile(
    rf"\b(INSERT\s+INTO|UPDATE|DELETE\s+FROM|TRUNCATE(\s+TABLE)?|COPY)\s+(lab\.)?{TABLE}\b", re.IGNORECASE
)
_HELPER_WRITE: Final = re.compile(rf"insert_row\(\s*\w+\s*,\s*[\"']{TABLE}[\"']")
_ORM_TABLE: Final = re.compile(rf"(__tablename__\s*=|Table\()\s*[\"']{TABLE}[\"']")


def _modules() -> dict[str, str]:
    return {
        path.relative_to(SRC).as_posix(): path.read_text(encoding="utf-8")
        for path in SRC.rglob("*.py")
        if "migrations" not in path.relative_to(SRC).parts
    }


def _writes(text: str) -> bool:
    return any(pattern.search(text) for pattern in (_SQL_WRITE, _HELPER_WRITE, _ORM_TABLE))


def test_only_reviewed_modules_name_the_exposure_table() -> None:
    naming = {name for name, text in _modules().items() if TABLE in text}
    assert naming == REVIEWED_NAMING


def test_only_the_lab_registry_writes_the_exposure_table() -> None:
    writers = {name for name, text in _modules().items() if _writes(text)}
    assert writers == REVIEWED_WRITERS


def test_no_script_outside_src_writes_the_exposure_table() -> None:
    for folder in ("scripts", "ops"):
        root = REPOSITORY / folder
        if not root.exists():
            continue
        assert not [
            p
            for p in root.rglob("*")
            if p.is_file()
            and p.suffix in {".py", ".sql", ".ps1", ".sh"}
            and TABLE in p.read_text(encoding="utf-8", errors="replace")
        ]


def _enclosing_methods_writing(tree: ast.Module) -> dict[str, ast.FunctionDef]:
    """Méthodes de ``PgLabRegistry`` dont le corps (fonctions et lambdas internes comprises) écrit dans la table."""
    found: dict[str, ast.FunctionDef] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == "PgLabRegistry":
            for method in node.body:
                if not isinstance(method, ast.FunctionDef):
                    continue
                for call in ast.walk(method):
                    if (
                        isinstance(call, ast.Call)
                        and isinstance(call.func, ast.Name)
                        and call.func.id == "insert_row"
                        and len(call.args) >= 2
                        and isinstance(call.args[1], ast.Constant)
                        and call.args[1].value == TABLE
                    ):
                        found[method.name] = method
    return found


def _calls(method: ast.FunctionDef) -> set[str]:
    return {call.func.id for call in ast.walk(method) if isinstance(call, ast.Call) and isinstance(call.func, ast.Name)}


def test_every_registry_write_goes_through_the_application_guard() -> None:
    tree = ast.parse((SRC / STORE).read_text(encoding="utf-8"))
    writing = _enclosing_methods_writing(tree)
    assert set(writing) == set(REVIEWED_WRITING_METHODS)
    for name, guard in REVIEWED_WRITING_METHODS.items():
        assert guard in _calls(writing[name]), f"{name} écrit sans {guard}"
