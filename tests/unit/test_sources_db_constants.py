"""Constantes de la migration 0011 (quarantaine persistante des sources, numéro provisoire) : cohérence avec le
contrat ``core.contracts.sources``, la matrice de droits proposée et les autres barrières de validation."""

from __future__ import annotations

import importlib.util
import re
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any, get_args

import pytest
from pydantic import ValidationError
from sqlalchemy import text

from tests.source_item_cases import FIELD_CASES, FieldCase
from traderia.core.contracts.base import Slug, Symbol
from traderia.core.contracts.enums import DataOrigin
from traderia.core.contracts.sources import (
    Acquisition,
    AvailabilityBasis,
    ItemText,
    LicenceRights,
    SourceItem,
    SourceKind,
    Url,
)
from traderia.core.ids import uuid7
from traderia.sources.adapter import EXTERNAL_REF_MAX_CHARS
from traderia.storage.db import roles as r

pytestmark = pytest.mark.unit

AT = datetime(2026, 12, 8, 12, tzinfo=UTC)

VERSIONS = Path(__file__).parents[2] / "src" / "traderia" / "storage" / "db" / "migrations" / "versions"
MIGRATION = VERSIONS / "0011_source_quarantine.py"


def _migration() -> ModuleType:
    spec = importlib.util.spec_from_file_location("migration_0011", MIGRATION)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


M = _migration()


def test_the_vocabularies_are_the_contract_ones() -> None:
    assert set(M.KINDS) == set(get_args(SourceKind))
    assert set(M.ACQUISITIONS) == set(get_args(Acquisition))
    assert set(M.BASES) == set(get_args(AvailabilityBasis))


def test_no_xm_origin_can_enter_the_quarantine() -> None:
    assert set(M.ORIGINS) == {o.value for o in DataOrigin if not o.value.startswith("XM_")}


def test_the_body_limit_is_the_contract_one() -> None:
    (field_info,) = get_args(ItemText)[1:]
    limits = [m.max_length for m in field_info.metadata if hasattr(m, "max_length")]
    assert limits == [r.SOURCE_ITEM_BODY_MAX_CHARS]
    assert r.SOURCE_ITEM_BODY_MAX_BYTES >= 4 * r.SOURCE_ITEM_BODY_MAX_CHARS  # UTF-8 : 4 octets au plus par caractère


def test_the_sources_role_stays_outside_the_roles_read_by_earlier_migrations() -> None:
    assert r.SOURCES_SERVICE_ROLE not in r.SERVICE_ROLES
    assert r.SOURCES_SERVICE_ROLE in r.ALL_SERVICE_ROLES
    assert set(r.SOURCES_READERS) <= set(r.SERVICE_ROLES)
    assert r.SOURCES_SERVICE_ROLE not in r.SOURCES_READERS


def test_the_writer_inserts_only_items_and_nobody_writes_marks() -> None:
    grants = r.SOURCES_TABLE_GRANTS
    assert set(grants) == {*r.SOURCE_TABLES, "environment"}
    privileges = {privilege for table in grants.values() for privilege in table}
    assert privileges == {"SELECT", "INSERT"}  # jamais UPDATE, DELETE, TRUNCATE, REFERENCES ni TRIGGER
    inserters = {(table, role) for table, g in grants.items() for role in g.get("INSERT", ())}
    assert inserters == {("source_items", r.SOURCES_SERVICE_ROLE)}
    assert r.SOURCES_SERVICE_ROLE not in grants["source_item_visibility"]["SELECT"]
    assert set(grants["source_item_visibility"]["SELECT"]) == set(r.SOURCES_READERS)
    assert set(grants["source_items"]["SELECT"]) == set(r.SOURCES_READERS)  # l'écrivain : par colonne
    assert grants["environment"] == {"SELECT": (r.SOURCES_SERVICE_ROLE,)}


def test_the_writer_reads_every_column_but_the_content() -> None:
    ddl = M.TABLES[0]
    body = ddl[ddl.index("(") + 1 :]
    columns = re.findall(r"^\s{8}([a-z_0-9]+) (?:uuid|text|timestamptz|integer|date|jsonb)", body, re.MULTILINE)
    assert len(columns) == len(set(columns))
    assert set(columns) == {*r.SOURCES_WRITER_COLUMNS, *r.SOURCE_CONTENT_COLUMNS}
    assert not set(r.SOURCES_WRITER_COLUMNS) & set(r.SOURCE_CONTENT_COLUMNS)
    grant = "GRANT SELECT ({', '.join(r.SOURCES_WRITER_COLUMNS)}) ON tia.source_items TO {ROLE}"
    assert grant in MIGRATION.read_text(encoding="utf-8")


def test_every_constraint_is_refused_first_by_a_trigger_that_quotes_no_value() -> None:
    table = M.TABLES[0]
    assert table.count("CHECK (") == len(M.RULES)  # aucune contrainte hors des règles partagées
    for name, rule in M.RULES.items():
        assert f"CONSTRAINT source_items_{name} CHECK ({rule.replace('@', '')})" in table
        assert f"IF ({rule.replace('@', 'NEW.')}) IS FALSE" in M.RULES_FUNCTION
    raised = re.findall(r"RAISE EXCEPTION '([^']*)'([^;]*);", M.RULES_FUNCTION)
    assert len(raised) == len(M.RULES)
    assert all("%" not in message and "NEW." not in rest for message, rest in raised)
    not_null = set(re.findall(r"^\s{8}(\w+) \S+ NOT NULL", table, re.MULTILINE)) | {"item_id"}
    assert not_null == set(M.REQUIRED)


def test_the_succession_trigger_reads_no_content_column() -> None:
    selected = re.search(r"SELECT (.+?) INTO prev", M.SUCCESSION_FUNCTION, re.DOTALL)
    assert selected is not None
    assert set(selected.group(1).replace(" ", "").split(",")) <= set(r.SOURCES_WRITER_COLUMNS)
    assert "SELECT *" not in M.SUCCESSION_FUNCTION


def test_the_writer_executes_only_the_environment_kind() -> None:
    assert r.SOURCES_FUNCTION_GRANTS == {"environment_kind()": (r.SOURCES_SERVICE_ROLE,)}


def test_every_function_of_the_migration_is_a_trigger_function_without_grant() -> None:
    source = MIGRATION.read_text(encoding="utf-8")
    created = set(re.findall(r"CREATE FUNCTION tia\.(\w+\(\))", source))
    assert created == set(r.SOURCES_TRIGGER_FUNCTIONS)
    assert not created & set(r.SOURCES_FUNCTION_GRANTS)


def test_every_function_pins_its_search_path_with_pg_temp_last() -> None:
    assert r.SOURCES_FUNCTION_SEARCH_PATH.split(", ")[-1] == "pg_temp"
    bodies = (M.SUCCESSION_FUNCTION, M.RULES_FUNCTION, M.ENVIRONMENT_FUNCTION, M.MARK_GUARD_FUNCTION, M.MARK_FUNCTION)
    for body in bodies:
        assert f"SET search_path = {r.SOURCES_FUNCTION_SEARCH_PATH} " in body
    definers = [body for body in bodies if "SECURITY DEFINER" in body]
    assert definers == [M.MARK_FUNCTION]


def test_the_mark_takes_the_sources_fence_and_only_it() -> None:
    lab_class, lab_key = r.LAB_COMMIT_FENCE
    assert f"pg_advisory_xact_lock_shared({r.SOURCES_COMMIT_FENCE[0]}, {r.SOURCES_COMMIT_FENCE[1]})" in M.MARK_FUNCTION
    assert f"{lab_class}, {lab_key}" not in M.MARK_FUNCTION
    assert f"lock_timeout = '{r.SOURCES_FENCE_LOCK_TIMEOUT}'" in M.MARK_FUNCTION


def test_the_fences_are_distinct_and_ordered_lab_then_sources() -> None:
    assert r.FENCE_ACQUISITION_ORDER == (r.LAB_COMMIT_FENCE, r.SOURCES_COMMIT_FENCE)
    assert len(set(r.FENCE_ACQUISITION_ORDER)) == len(r.FENCE_ACQUISITION_ORDER)
    for fence_class, fence_key in r.FENCE_ACQUISITION_ORDER:
        assert 0 < fence_class < 2**31 and 0 < fence_key < 2**31  # deux int4


def test_no_migration_takes_both_commit_fences() -> None:
    lab = "{}, {}".format(*r.LAB_COMMIT_FENCE)
    sources = "{}, {}".format(*r.SOURCES_COMMIT_FENCE)
    for path in sorted(VERSIONS.glob("0*.py")):
        rendered = path.read_text(encoding="utf-8")
        if path == MIGRATION:
            rendered = M.MARK_FUNCTION  # la seule fonction de la 0011 qui prend une barrière
        assert not (lab in rendered and sources in rendered), path.name
    assert "LAB_COMMIT_FENCE" not in MIGRATION.read_text(encoding="utf-8")


def test_the_role_timeouts_bound_every_transaction() -> None:
    assert set(r.SOURCES_ROLE_TIMEOUTS) == {"statement_timeout", "idle_in_transaction_session_timeout", "lock_timeout"}
    assert all(re.fullmatch(r"[1-9][0-9]*s", value) for value in r.SOURCES_ROLE_TIMEOUTS.values())


def test_the_migration_is_provisional_after_0009() -> None:
    assert (M.revision, M.down_revision) == ("0011", "0009")
    assert "source_items" in r.ENVIRONMENT_EXEMPT
    assert "source_item_visibility" not in r.ENVIRONMENT_EXEMPT  # aucune provenance : hors de la garde de la 0003


def test_the_role_setup_corrects_dangerous_attributes_but_never_login() -> None:
    assert r.SOURCES_ROLE_ATTRIBUTES.split() == [
        "NOSUPERUSER",
        "NOCREATEDB",
        "NOCREATEROLE",
        "NOREPLICATION",
        "NOBYPASSRLS",
    ]
    setup = M._role_setup("some_role")
    assert r.SOURCES_SERVICE_ROLE not in setup
    assert setup.count("LOGIN") == 1 and "CREATE ROLE some_role NOLOGIN; END IF;" in setup
    altered = setup.split("rolbypassrls)) THEN ", 1)[1]  # conditionnel : seulement si un attribut est présent
    assert altered.startswith(f"ALTER ROLE some_role {r.SOURCES_ROLE_ATTRIBUTES}; END IF;")
    assert "pg_auth_members" in setup
    assert M._role_setup() == setup.replace("some_role", r.SOURCES_SERVICE_ROLE)


def _constraints(alias: Any) -> dict[str, Any]:
    (info,) = get_args(alias)[1:]
    found: dict[str, Any] = {}
    for part in info.metadata:
        for name in ("min_length", "max_length", "pattern"):
            if getattr(part, name, None) is not None:
                found[name] = getattr(part, name)
    return found


def test_no_statement_holds_an_accidental_bind_parameter() -> None:
    """``op.execute`` lit « :mot » comme un paramètre : une classe POSIX d'expression régulière casserait la montée."""
    bodies = (M.SUCCESSION_FUNCTION, M.RULES_FUNCTION, M.ENVIRONMENT_FUNCTION, M.MARK_GUARD_FUNCTION, M.MARK_FUNCTION)
    for statement in (*M.TABLES, *bodies, M._role_setup(), M._role_reset(), M._refuse_if_rows()):
        assert text(statement).compile().params == {}, statement[:80]


def test_the_adapter_reference_limit_is_the_contract_one() -> None:
    limits = [m.max_length for m in SourceItem.model_fields["external_ref"].metadata if hasattr(m, "max_length")]
    nested = [a for a in get_args(SourceItem.model_fields["external_ref"].annotation) if get_args(a)]
    limits += [_constraints(a)["max_length"] for a in nested]
    assert limits == [EXTERNAL_REF_MAX_CHARS]


def test_patterns_and_lengths_are_the_contract_ones() -> None:
    slug, url, symbol = _constraints(Slug), _constraints(Url), _constraints(Symbol)
    assert (slug["pattern"].replace("\\-", "-"), slug["min_length"], slug["max_length"]) == M.SOURCE_ID
    assert (url["pattern"], url["max_length"]) == M.URL
    assert symbol["min_length"] == 1
    assert (symbol["pattern"].replace("\\-", "-"), symbol["max_length"]) == (f"^{M.SYMBOL[0]}+$", M.SYMBOL[1])


@pytest.mark.parametrize("case", FIELD_CASES, ids=lambda c: c.name)
def test_the_contract_agrees_with_each_boundary_case(case: FieldCase) -> None:
    fields: dict[str, Any] = {
        "item_id": uuid7(),
        "source_id": "sec-edgar",
        "kind": "OFFICIAL",
        "data_origin": "EXTERNAL_HISTORICAL",
        "acquisition": "LIVE",
        "fetched_at": AT,
        "available_at": AT,
        "availability_basis": "OBSERVED_FETCH",
        "title": "t",
        "body": "b",
        "rights": LicenceRights(automated_collection=True, storage=True, evidence="art. 2", reviewed_on=AT.date()),
        case.field: case.value,
    }
    fields.setdefault("content_sha256", SourceItem.digest(fields["title"], fields["body"]))
    if case.rule is None:
        SourceItem.model_validate(fields)
        return
    assert case.rule in M.RULES
    with pytest.raises(ValidationError):
        SourceItem.model_validate(fields)


@pytest.mark.parametrize("case", [c for c in FIELD_CASES if c.field == "symbols"], ids=lambda c: c.name)
def test_the_symbols_pattern_reads_the_array_text_as_the_contract_reads_its_elements(case: FieldCase) -> None:
    """Forme texte d'un tableau PostgreSQL reproduite ici ; la base elle-même est éprouvée en intégration."""

    def element(value: str) -> str:
        bare = re.fullmatch(r"[^{}\",\\\s]+", value) and value.upper() != "NULL"
        escaped = value.replace("\\", "\\\\").replace('"', '\\"')
        return value if bare else f'"{escaped}"'

    rendered = "{" + ",".join(element(v) for v in case.value) + "}"
    matches = re.fullmatch(M.SYMBOLS_TEXT.strip("^$"), rendered) is not None and len(case.value) <= 50
    assert matches == (case.rule is None)
