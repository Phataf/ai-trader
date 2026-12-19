"""Tables qui portent l'identité du compte (numéro ou serveur) : inventaire tiré des contrats enregistrés.

Un contrat enregistré qui gagne un tel champ fait échouer ce test : la table doit alors être revue avant toute écriture
(``docs/ui/proposition-vues-comptes.md``)."""

from __future__ import annotations

import ast
import inspect
import typing
from collections.abc import Iterator
from pathlib import Path

from pydantic import BaseModel

from traderia.api import read
from traderia.storage.db import records
from traderia.storage.db import roles as r

IDENTITY_FIELDS = {"login", "server", "expected_login", "expected_server"}
IDENTITY_TABLES = {
    "account_snapshots": {"login", "server"},
    "deals": {"login", "server"},
    "order_commands": {"expected_login", "expected_server"},
    "management_commands": {"expected_login", "expected_server"},
    "symbol_specs": {"server"},
}


def _models(annotation: object) -> Iterator[type[BaseModel]]:
    if inspect.isclass(annotation) and issubclass(annotation, BaseModel):
        yield annotation
    for argument in typing.get_args(annotation):
        yield from _models(argument)


def _identity(model: type[BaseModel], seen: frozenset[type[BaseModel]] = frozenset()) -> set[str]:
    if model in seen:
        return set()
    found: set[str] = set()
    for name, field in model.model_fields.items():
        if name in IDENTITY_FIELDS:
            found.add(name)
        for nested in _models(field.annotation):
            found |= _identity(nested, seen | {model})
    return found


def test_the_inventory_matches_the_stored_contracts() -> None:
    found = {spec.table: _identity(model) for model, spec in records.SPECS.items()}
    assert {table: fields for table, fields in found.items() if fields} == IDENTITY_TABLES


def test_the_downgrade_locks_exactly_these_tables_in_the_agreed_order() -> None:
    """Ordre commun avec la migration du chantier 1 (``docs/ui/proposition-vues-comptes.md``)."""
    assert tuple(IDENTITY_TABLES) == r.UI_IDENTITY_TABLES
    assert set(r.UI_IDENTITY_TABLES) <= set(r.ALL_TABLES)


def test_the_interface_has_no_right_on_these_tables() -> None:
    assert not set(IDENTITY_TABLES) & set(r.UI_COLUMN_GRANTS)
    exposed = {c for columns in (*r.UI_COLUMN_GRANTS.values(), *r.UI_VIEW_COLUMNS.values()) for c in columns}
    assert not exposed & (IDENTITY_FIELDS | {"payload", "payload_sha256", "comment"})


def test_the_api_names_none_of_these_tables_in_its_sql() -> None:
    tree = ast.parse(Path(read.__file__).read_text(encoding="utf-8"))
    statements = [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and "FROM tia." in node.value
    ]
    assert statements  # sinon le test ne prouverait rien
    for table in IDENTITY_TABLES:
        assert not [sql for sql in statements if f"tia.{table} " in f"{sql} "]
