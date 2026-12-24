"""Constantes de la migration des budgets d'IA : cohérence avec le contrat, la migration et les autres espaces de
verrous (DDL approuvée par la coordination le 2026-12-07)."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from pathlib import Path
from uuid import UUID

import pytest

from traderia.core.contracts.models import ALL_ROLES, BUDGET_ALERT_FRACTION, ModelBudgetPolicy
from traderia.models_gateway.budget import BudgetScope
from traderia.models_gateway.caps import ModelSpendAuthorization, cap_key, effective_caps
from traderia.storage.db import roles as r

pytestmark = pytest.mark.unit

MIGRATION = (
    Path(__file__).parents[2]
    / "src"
    / "traderia"
    / "storage"
    / "db"
    / "migrations"
    / "versions"
    / "0008_model_budgets.py"
)
TRIGGER_FUNCTIONS = {"stamp_model_call"}


def test_the_model_role_stays_outside_the_roles_read_by_earlier_migrations() -> None:
    assert r.MODEL_SERVICE_ROLE not in r.SERVICE_ROLES
    assert set(r.ALL_SERVICE_ROLES) == {*r.SERVICE_ROLES, r.MODEL_SERVICE_ROLE, r.SOURCES_SERVICE_ROLE}


# Espaces de texte déjà pris hors de ``ADVISORY_NAMESPACES`` : ``storage.db.records`` et ``streams``. Les clés du
# laboratoire (0002 et 0010) sont enregistrées dans ``ADVISORY_NAMESPACES`` sous leur forme exacte.
OTHER_TEXT_NAMESPACES = ("ledger:", "stream:")
LAB_KEYS = ("lab.experiment:", "lab.knowledge:", "lab.strategy:", "lab.family:")


def test_no_advisory_lock_namespace_prefixes_another() -> None:
    assert "model:" in r.ADVISORY_NAMESPACES
    assert set(LAB_KEYS) <= set(r.ADVISORY_NAMESPACES)
    names = [name for name in r.ADVISORY_NAMESPACES if name != "int4-pair"] + list(OTHER_TEXT_NAMESPACES)
    for a in names:
        for b in names:
            assert a == b or not b.startswith(a), (a, b)


def test_the_database_alert_threshold_is_the_contract_one() -> None:
    assert Decimal(r.MODEL_ALERT_FRACTION) == BUDGET_ALERT_FRACTION


def test_only_the_cost_tables_are_exempt_from_the_environment_guard() -> None:
    assert set(r.ENVIRONMENT_EXEMPT) == {
        "costs",
        "model_calls",
        "source_items",
        "durable_readings",
        "command_transitions",
        "stop_move_releases",
        "position_tickets",
    }
    assert all(reason.strip() for reason in r.ENVIRONMENT_EXEMPT.values())


def test_every_function_of_the_migration_has_a_declared_grant() -> None:
    source = MIGRATION.read_text(encoding="utf-8")
    created = set(re.findall(r"CREATE FUNCTION tia\.(\w+)\(", source)) - TRIGGER_FUNCTIONS
    declared = {signature.split("(", 1)[0] for signature in r.MODEL_FUNCTION_GRANTS}
    assert created == declared
    granted = {role for roles in r.MODEL_FUNCTION_GRANTS.values() for role in roles}
    assert granted <= set(r.ALL_SERVICE_ROLES)
    assert "tia_lab" not in {
        role for sig, roles in r.MODEL_FUNCTION_GRANTS.items() if "lab_" not in sig for role in roles
    }


def test_the_readers_and_tables_are_consistent() -> None:
    assert set(r.MODEL_READERS) <= set(r.ALL_SERVICE_ROLES)
    assert r.MODEL_TABLES[0] == "model_gateway_leases"
    assert "model_gateway_leases" not in r.MODEL_APPEND_ONLY
    assert len(set(r.MODEL_TABLES)) == len(r.MODEL_TABLES)


def test_every_key_the_gateway_produces_fits_the_database_bounds() -> None:
    policy = ModelBudgetPolicy(
        policy_version=1,
        per_request_max_usd=Decimal("0.5"),
        global_daily_usd=Decimal("5"),
        per_role_daily_usd={},
        per_experiment_daily_usd={"trader-a": Decimal("1")},
        shadow_daily_usd=Decimal("0.5"),
    )
    authorization = ModelSpendAuthorization(
        paid_daily_usd_authorized=Decimal("0"), decided_on=date(2026, 12, 7), decided_by="OWNER", note="test"
    )
    caps = effective_caps(policy, authorization)
    assert len(caps) <= r.MODEL_MAX_CAP_KEYS
    assert all(re.fullmatch(r.MODEL_CAP_KEY_RE, key) for key in caps)
    for role in ALL_ROLES:
        widest = BudgetScope(
            day=date(2026, 12, 8),
            role=role,
            experiment_id="trader-a",
            lab_experiment_id=UUID("01938a6e-0000-7000-8000-000000000000"),
            shadow=True,
        )
        keys = [cap_key(key) for key in widest.budget_keys()]
        assert len(keys) <= r.MODEL_MAX_KEYS
        assert all(re.fullmatch(r.MODEL_BUDGET_KEY_RE, key) for key in keys), keys
