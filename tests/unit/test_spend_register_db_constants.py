"""Constantes de la migration du registre des autorisations de dépense (ADR 0041 révisée, N7-2 ; numéro provisoire) :
cohérence avec la passerelle, matrice de droits et chaîne Alembic. Sans base de données."""

from __future__ import annotations

import importlib.util
import re
from pathlib import Path
from types import ModuleType

import pytest

from tests.spend_authorization_support import EphemeralSigner, payload
from traderia.models_gateway.spend_authorization import MAX_VALIDITY
from traderia.models_gateway.spend_register import FIRST_VALIDITY, WITNESS_MAX_AGE
from traderia.storage.db import roles as r

pytestmark = pytest.mark.unit

VERSIONS = Path(__file__).parents[2] / "src" / "traderia" / "storage" / "db" / "migrations" / "versions"


def _load(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(f"migration_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


(MIGRATION_PATH,) = VERSIONS.glob("*_ai_spend_register.py")
MIGRATION = _load(MIGRATION_PATH)


def test_the_migration_is_the_single_head_of_the_chain() -> None:
    others = [_load(p) for p in VERSIONS.glob("0*.py") if p != MIGRATION_PATH]
    revisions = {m.revision for m in others}
    assert MIGRATION.down_revision in revisions
    assert not [m for m in others if m.down_revision == MIGRATION.revision]
    assert [m for m in others if m.down_revision == MIGRATION.down_revision] == []  # aucune branche
    assert MIGRATION_PATH.name.startswith(f"{MIGRATION.revision}_")


def test_the_durations_match_the_gateway() -> None:
    assert FIRST_VALIDITY.days == r.SPEND_FIRST_VALIDITY_DAYS
    assert MAX_VALIDITY.days == r.SPEND_MAX_VALIDITY_DAYS
    assert WITNESS_MAX_AGE.total_seconds() == 26 * 3600


@pytest.mark.parametrize(
    ("key_id", "accepted"), [("aispend-2027-03", True), ("owner-2026", True), ("srcrights-1", False)]
)
def test_the_key_pattern_admits_spend_and_owner_keys_only(key_id: str, accepted: bool) -> None:
    assert bool(re.fullmatch(r.SPEND_KEY_RE, key_id)) is accepted


def test_the_rights_matrix_keeps_services_and_the_interface_out() -> None:
    assert r.SPEND_WRITER not in (r.MODEL_SERVICE_ROLE, "tia_ui", r.SOURCES_SERVICE_ROLE)
    assert "tia_ui" not in r.SPEND_READERS
    assert set(r.SPEND_READERS) == {r.MODEL_SERVICE_ROLE, r.SPEND_WRITER}
    assert all(roles == (r.SPEND_WRITER,) for roles in r.SPEND_FUNCTION_GRANTS.values())
    assert r.SPEND_FUNCTION_SEARCH_PATH.endswith("pg_temp")


def _declared(sql: str) -> dict[str, str]:
    """Signature déclarée de chaque fonction créée : nom -> types des paramètres, dans l'ordre."""
    found = {}
    for name, params in re.findall(r"CREATE FUNCTION tia\.(\w+)\(([^)]*)\)", sql):
        types = [" ".join(p.split()[1:]) for p in params.split(",") if p.strip()]
        found[name] = ", ".join(types)
    return found


def test_the_granted_signatures_are_the_created_ones() -> None:
    declared = _declared(MIGRATION.CREATE_IDENTITY_FUNCTION + MIGRATION.CREATE_INSCRIBE_FUNCTION)
    granted = {sig.split("(")[0]: sig.split("(")[1].rstrip(")") for sig in r.SPEND_FUNCTION_GRANTS}
    assert declared == granted


@pytest.mark.parametrize("sql", ["CREATE_IDENTITY_FUNCTION", "CREATE_INSCRIBE_FUNCTION"])
def test_each_function_is_a_definer_with_a_fixed_search_path(sql: str) -> None:
    text = getattr(MIGRATION, sql)
    assert "SECURITY DEFINER" in text and f"SET search_path = {r.SPEND_FUNCTION_SEARCH_PATH}" in text


def test_a_realistic_signed_document_fits_the_raw_bound() -> None:
    long_note = payload(note="x" * 500)
    assert len(EphemeralSigner().sign(long_note)) < r.SPEND_RAW_MAX_BYTES


def test_no_error_message_quotes_a_value() -> None:
    """Les messages de la fonction d'inscription nomment la règle ; aucun ``%`` n'y insère une valeur."""
    messages = re.findall(r"RAISE EXCEPTION '([^']*)'", MIGRATION.CREATE_INSCRIBE_FUNCTION)
    assert messages and all("%" not in m for m in messages)
