"""Garde du budget de variantes, hors base : les valeurs de la migration sont celles du code et du contrat."""

from __future__ import annotations

import importlib
import re
from typing import get_args

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory

from traderia.core.contracts.base import Slug
from traderia.core.contracts.lab import STRATEGY_KINDS
from traderia.lab.library.budget import OWNER_MAX_VARIANTS
from traderia.storage.db import migrate
from traderia.storage.db import roles as r

VERSIONS = "traderia.storage.db.migrations.versions"


@pytest.fixture(name="guard")
def _guard() -> object:
    return importlib.import_module(f"{VERSIONS}.0013_lab_family_budget")


def test_the_limit_is_the_owner_decision(guard: object) -> None:
    assert getattr(guard, "MAX_VARIANTS") == OWNER_MAX_VARIANTS == 24  # noqa: B009 - module chargé par son nom


def test_the_strategy_kinds_are_those_of_the_contract(guard: object) -> None:
    kinds = getattr(guard, "STRATEGY_KINDS")  # noqa: B009
    assert set(kinds) == STRATEGY_KINDS and len(kinds) == len(STRATEGY_KINDS)


def test_the_family_pattern_is_the_contract_slug(guard: object) -> None:
    field = get_args(Slug)[1]
    bounds = {type(item).__name__: item for item in field.metadata}
    pattern = next(item.pattern for item in field.metadata if hasattr(item, "pattern"))
    assert getattr(guard, "FAMILY_PATTERN") == pattern  # noqa: B009
    assert getattr(guard, "FAMILY_LENGTH") == (bounds["MinLen"].min_length, bounds["MaxLen"].max_length)  # noqa: B009


def test_the_lock_namespaces_are_shared_and_registered(guard: object) -> None:
    closing = importlib.import_module(f"{VERSIONS}.0010_lab_validation_rules")
    family, lineage = getattr(guard, "FAMILY_NAMESPACE"), getattr(guard, "LINEAGE_NAMESPACE")  # noqa: B009
    assert family == closing.FAMILY_NAMESPACE  # même verrou que la fermeture des familles
    assert {family, lineage} <= set(r.ADVISORY_NAMESPACES)


def test_the_function_runs_with_the_writer_rights_and_sees_earlier_rows(guard: object) -> None:
    source = getattr(guard, "CHECK_FAMILY_BUDGET")  # noqa: B009
    assert "SET search_path = pg_catalog, lab, pg_temp" in source
    assert re.search(r"SECURITY DEFINER|\bSTABLE\b|\bIMMUTABLE\b", source) is None


def test_the_migrations_form_a_single_chain() -> None:
    """Deux migrations au même parent donnent deux têtes : un texte fusionné sans conflit peut le cacher. Lecture des
    fichiers seulement, aucune base."""
    config = Config()
    config.set_main_option("script_location", str(migrate.MIGRATIONS_DIR))
    scripts = ScriptDirectory.from_config(config)
    assert len(scripts.get_heads()) == 1, scripts.get_heads()
    parents = [script.down_revision for script in scripts.walk_revisions()]
    assert parents.count(None) == 1 and len(set(parents)) == len(parents)
    assert len(parents) == len(list(migrate.MIGRATIONS_DIR.glob("versions/[0-9]*.py")))
