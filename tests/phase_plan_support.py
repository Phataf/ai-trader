"""Plans de phase de recette fictifs (ADR 0049) pour les tests : aucune valeur n'est celle d'un plan réel."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from tests.factories import NOW, mandate
from traderia.core.contracts import AssetClass, LossBudget, Mandate, OrderType, RecettePhasePlan, Side

PLAN_ID = UUID("0199a000-0000-7000-8000-000000000001")
SECOND_PLAN_ID = UUID("0199a000-0000-7000-8000-000000000002")
START = NOW
END = NOW + timedelta(days=3)


def rank(number: int = 1, **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = dict(
        rank=number,
        symbol="EURUSD",
        side=Side.BUY,
        order_type=OrderType.MARKET,
        stop_distance_points=50,
        target_distance_points=500,
        distance_tolerance_points=5,
        volume_lots=Decimal("0.01"),
        window_start=START + timedelta(hours=number),
        window_end=START + timedelta(hours=number, minutes=30),
        estimated_stop_risk_usd=Decimal("3"),
        expected_outcome="EXECUTED",
    )
    base.update(over)
    return base


def cap(measure: str, scope: str, limit: int) -> dict[str, Any]:
    return dict(measure=measure, scope=scope, limit=limit)


def caps(**limits: int) -> tuple[dict[str, Any], ...]:
    """Plafonds triés par mesure puis portée. Une clé vaut ``<MESURE>__<PORTEE>`` ; ``0`` retire le plafond."""
    values = {
        "ACCEPTANCE_ORDERS__PHASE": 25,
        "OPENS__PHASE": 12,
        "OPEN_ATTEMPTS__CAMPAIGN": 450,
        "OPEN_ATTEMPTS__PHASE": 18,
        "TRADE_REQUESTS__CAMPAIGN": 1000,
        "TRADE_REQUESTS__PHASE": 30,
    }
    values.update(limits)
    ordered = sorted((key.split("__"), limit) for key, limit in values.items() if limit)
    return tuple(cap(measure, scope, limit) for (measure, scope), limit in ordered)


def plan(**over: Any) -> RecettePhasePlan:
    base: dict[str, Any] = dict(
        plan_id=PLAN_ID,
        campaign_id="recette-a",
        phase_id="phase-1",
        horizon="SCALP",
        version=1,
        issued_at=NOW - timedelta(hours=1),
        mandate_id="m1-demo",
        mandate_version=1,
        mode="DEMO",
        account_ref="xm-demo-a",
        valid_from=START,
        valid_until=END,
        caps=caps(),
        closing_reserve_requests=2,
        ranks=(rank(1), rank(2)),
        phase_loss_budget_usd=Decimal("30"),
        campaign_loss_budget_usd=Decimal("60"),
        max_phase_trading_days=3,
        max_campaign_calendar_days=14,
    )
    base.update(over)
    return RecettePhasePlan.model_validate(base)


def next_version(previous: RecettePhasePlan, **over: Any) -> RecettePhasePlan:
    fields = previous.model_dump()
    fields.update(version=previous.version + 1, supersedes_version=previous.version)
    fields.update(over)
    return RecettePhasePlan.model_validate(fields)


def second_phase(first: RecettePhasePlan, **over: Any) -> RecettePhasePlan:
    """Phase 2 de la même campagne, qui commence quand la phase 1 finit."""
    start: datetime = first.valid_until
    fields: dict[str, Any] = dict(
        plan_id=SECOND_PLAN_ID,
        phase_id="phase-2",
        previous_phase_id=first.phase_id,
        valid_from=start,
        valid_until=start + timedelta(days=3),
        ranks=(rank(1, window_start=start, window_end=start + timedelta(minutes=30)),),
    )
    fields.update(over)
    return plan(**fields)


def recette_mandate(total: str | None = "100", **over: Any) -> Mandate:
    over.setdefault("allowed_asset_classes", (AssetClass.FX_MAJOR,))
    return mandate(loss_budget=LossBudget(total_usd=None if total is None else Decimal(total)), **over)
