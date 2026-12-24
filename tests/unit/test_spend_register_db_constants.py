"""Constantes de la migration du registre des autorisations de dépense (ADR 0041 révisée, N7-2 ; numéro provisoire) :
cohérence avec la passerelle, matrice de droits et chaîne Alembic. Sans base de données."""

from __future__ import annotations

import importlib.util
import re
from collections.abc import Mapping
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


def test_the_migration_sits_in_a_single_linear_chain() -> None:
    others = [_load(p) for p in VERSIONS.glob("0*.py") if p != MIGRATION_PATH]
    revisions = {m.revision for m in others}
    assert MIGRATION.down_revision in revisions
    assert len([m for m in others if m.down_revision == MIGRATION.revision]) <= 1  # une suite au plus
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


# --- rôle d'écriture dédié (option B, décision V17-k) et réservation sous le montant signé ---------------------------


def _strings(value: object) -> set[str]:
    if isinstance(value, str):
        return {value}
    if isinstance(value, dict | Mapping):
        return {s for k, v in value.items() for s in (_strings(k) | _strings(v))}
    if isinstance(value, tuple | list | set | frozenset):
        return {s for item in value for s in _strings(item)}
    return set()


def test_the_writer_is_a_dedicated_role_outside_the_services() -> None:
    assert r.SPEND_WRITER == "tia_spend_admin"
    assert r.SPEND_WRITER not in (*r.ALL_SERVICE_ROLES, *r.SERVICE_ROLES, r.OWNER_ROLE)


def test_the_writer_holds_no_right_outside_the_register() -> None:
    """Aucune autre matrice du module ne nomme le rôle : ni plafonds de budget, ni décisions, ni coûts."""
    for name, value in vars(r).items():
        if name.startswith(("SPEND_", "_")) or not name.isupper():
            continue
        assert r.SPEND_WRITER not in _strings(value), name


def test_the_administration_role_neither_reads_nor_writes_the_register() -> None:
    assert "tia_ops" not in r.SPEND_READERS
    assert all("tia_ops" not in roles for roles in r.SPEND_FUNCTION_GRANTS.values())
    assert all("tia_ops" not in roles for roles in r.SPEND_BOUND_FUNCTION_GRANTS.values())


def test_the_writer_role_is_created_without_login_and_never_given_a_password() -> None:
    sql = MIGRATION.writer_role_setup()
    assert f"CREATE ROLE {r.SPEND_WRITER} NOLOGIN" in sql
    assert f"ALTER ROLE {r.SPEND_WRITER} {r.SPEND_WRITER_ATTRIBUTES}" in sql
    assert "PASSWORD" not in sql.upper() and " LOGIN" not in sql.replace("NOLOGIN", "")
    assert "pg_auth_members" in sql  # une appartenance, dans un sens ou dans l'autre, annule la migration


def test_only_the_gateway_reserves_under_the_signed_amount() -> None:
    assert list(r.SPEND_BOUND_FUNCTION_GRANTS.values()) == [(r.MODEL_SERVICE_ROLE,)]
    declared = _declared(MIGRATION.CREATE_SIGNED_RESERVE_FUNCTION)
    granted = {sig.split("(")[0]: sig.split("(")[1].rstrip(")") for sig in r.SPEND_BOUND_FUNCTION_GRANTS}
    assert declared == granted


def test_the_signed_reservation_is_a_definer_that_locks_before_reading() -> None:
    sql = MIGRATION.CREATE_SIGNED_RESERVE_FUNCTION
    assert "SECURITY DEFINER" in sql and f"SET search_path = {r.SPEND_FUNCTION_SEARCH_PATH}" in sql
    assert sql.index("FOR SHARE") < sql.index("pg_advisory_xact_lock") < sql.index("model_budget_committed_on")
    assert sql.index("model_budget_committed_on") < sql.index("tia.reserve_model_budget(")


def test_both_writing_functions_recheck_the_opening_of_the_writer_on_each_call() -> None:
    """E5d : arrêt brutal et sessions restées ouvertes après l'échéance. Chaque fonction d'écriture revérifie, à chaque
    appel, que le rôle d'écriture qui l'appelle est ouvert, avec une échéance finie et future."""
    module = MIGRATION
    for sql in (module.CREATE_IDENTITY_FUNCTION, module.CREATE_INSCRIBE_FUNCTION):
        body = sql.split("BEGIN", 1)[1]
        guard = body.split("END IF;", 1)[0]
        assert f"session_user = '{r.SPEND_WRITER}'" in guard
        assert "rolcanlogin" in guard and "rolvaliduntil > clock_timestamp()" in guard
        assert "rolvaliduntil <> 'infinity'" in guard
        assert "ouverture du rôle d''écriture" in guard


def test_the_closing_statements_remove_login_password_and_sessions() -> None:
    statements = " ; ".join(MIGRATION.writer_close_statements())
    assert f"ALTER ROLE {r.SPEND_WRITER} NOLOGIN PASSWORD NULL VALID UNTIL '-infinity'" in statements
    assert "pg_terminate_backend" in statements and f"usename = '{r.SPEND_WRITER}'" in statements
