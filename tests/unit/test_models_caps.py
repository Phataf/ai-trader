"""Plafonds effectifs des budgets d'IA : politique bornée par l'autorisation explicite du propriétaire (décision de la
coordination du 2026-12-07)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from traderia.core.contracts.models import ALL_ROLES, ModelBudgetPolicy
from traderia.models_gateway.caps import (
    ModelSpendAuthorization,
    cap_key,
    effective_caps,
    file_sha256,
    load_authorization,
)

pytestmark = pytest.mark.unit

AUTHORIZATION = Path(__file__).parents[2] / "config" / "models" / "authorization.yaml"
POLICY = ModelBudgetPolicy(
    policy_version=1,
    per_request_max_usd=Decimal("0.5"),
    global_daily_usd=Decimal("5"),
    per_role_daily_usd={"TRADE_DECISION": Decimal("2")},
    per_experiment_daily_usd={"trader-a": Decimal("1.5")},
    shadow_daily_usd=Decimal("0.5"),
)


def authorized(amount: str, **over: Any) -> ModelSpendAuthorization:
    fields: dict[str, Any] = {
        "paid_daily_usd_authorized": Decimal(amount),
        "decided_on": date(2026, 12, 7),
        "decided_by": "OWNER",
    }
    fields.update(over)
    return ModelSpendAuthorization.model_validate(fields)


def test_the_shipped_authorization_keeps_paid_spend_at_zero() -> None:
    shipped = load_authorization(AUTHORIZATION)
    assert shipped.paid_daily_usd_authorized == 0 and shipped.decided_by == "OWNER"
    assert set(effective_caps(POLICY, shipped).values()) == {Decimal("0")}
    assert len(file_sha256(AUTHORIZATION)) == 64


def test_the_authorization_is_explicit_and_closed() -> None:
    with pytest.raises(ValidationError):
        ModelSpendAuthorization.model_validate({"decided_on": date(2026, 12, 7), "decided_by": "OWNER"})
    with pytest.raises(ValidationError):
        authorized("1", decided_by="AGENT")
    with pytest.raises(ValidationError):
        authorized("-1")
    with pytest.raises(ValidationError):
        authorized("1", extra_field=True)


def test_each_cap_is_the_policy_bounded_by_the_authorization() -> None:
    caps = effective_caps(POLICY, authorized("1"))
    assert caps["global"] == Decimal("1") and caps["shadow"] == Decimal("0.5")
    assert caps["role:TRADE_DECISION"] == Decimal("1") and caps["experiment:trader-a"] == Decimal("1")


def test_the_cap_set_is_complete_with_every_role_defaulting_to_the_global_cap() -> None:
    caps = effective_caps(POLICY, authorized("100"))
    assert {k for k in caps if k.startswith("role:")} == {f"role:{r}" for r in ALL_ROLES}
    assert caps["role:TRADE_DECISION"] == Decimal("2") and caps["role:RESEARCH"] == Decimal("5")
    assert [k for k in caps if k.startswith("experiment:")] == ["experiment:trader-a"]


def test_ledger_keys_map_to_cap_keys_without_the_day() -> None:
    assert cap_key(("global", "2026-12-07")) == "global"
    assert cap_key(("role", "NEWS_TRIAGE", "2026-12-07")) == "role:NEWS_TRIAGE"
    assert cap_key(("experiment", "trader-b", "2026-12-07")) == "experiment:trader-b"
    assert cap_key(("lab", "0190c0de-0000-7000-8000-000000000000")) == "lab:0190c0de-0000-7000-8000-000000000000"
    with pytest.raises(ValueError, match="inconnue"):
        cap_key(("other",))
