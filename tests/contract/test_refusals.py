"""Règles de refus des contrats que les autres fichiers de tests n'exerçaient pas (revue avant gel, 2026-12-06).

Chaque cas construit un objet invalide et vérifie qu'il est refusé avec le motif attendu : aucune règle d'un contrat
figé ne reste sans preuve qu'elle se déclenche.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from pydantic import BaseModel, ValidationError

from tests.factories import NOW, certificate, command, intent, management, mandate
from traderia.core.contracts import (
    Approach,
    CheckResult,
    CommandStatus,
    ComplianceDecision,
    ComplianceStatus,
    DataOrigin,
    ExecutionReport,
    LossBudget,
    ManagementAction,
    OrderType,
    RiskDecision,
    RiskDecisionStatus,
    RiskLimits,
    Side,
    TradingMode,
)
from traderia.core.contracts.base import ContractModel

OK = CheckResult(rule_id="spread", passed=True)
KO = CheckResult(rule_id="spread", passed=False, detail="spread trop large")

Case = tuple[Callable[..., BaseModel], dict[str, Any], str]

CASES: list[Case] = [
    # niveaux de prix et ordres en attente
    (intent, {"take_profit": Decimal("4500")}, "côté opposé au stop"),
    (intent, {"side": Side.SELL, "stop_loss": Decimal("4600"), "take_profit": Decimal("4650")}, "côté opposé"),
    (command, {"take_profit": Decimal("4530.10")}, "côté opposé au stop"),
    (
        intent,
        {
            "order_type": OrderType.LIMIT,
            "entry_price": Decimal("4550"),
            "pending_expires_at": NOW + timedelta(hours=1),
            "take_profit": Decimal("4540"),
        },
        "achat : l'objectif",
    ),
    (
        intent,
        {
            "order_type": OrderType.LIMIT,
            "side": Side.SELL,
            "entry_price": Decimal("4550"),
            "pending_expires_at": NOW + timedelta(hours=1),
            "stop_loss": Decimal("4600"),
            "take_profit": Decimal("4560"),
        },
        "vente : l'objectif",
    ),
    (intent, {"expires_at": NOW}, "expires_at doit suivre"),
    (intent, {"order_type": OrderType.LIMIT}, "exige un prix d'entrée"),
    (command, {"price": Decimal("4550")}, "n'a pas de prix"),
    (command, {"order_type": OrderType.STOP}, "exige un prix"),
    # commandes de gestion
    (management, {"position_ticket": None, "order_ticket": 9}, "vise une position"),
    (
        management,
        {"action": ManagementAction.CLOSE, "new_stop_loss": None, "close_volume_lots": Decimal("0.01")},
        "close_volume_lots",
    ),
    (
        management,
        {
            "action": ManagementAction.CANCEL_PENDING,
            "position_ticket": None,
            "order_ticket": 9,
            "new_stop_loss": None,
            "current_stop_loss": None,
            "position_volume_lots": None,
        },
        "ne décrit aucune position",
    ),
    (
        management,
        {"action": ManagementAction.CLOSE, "new_stop_loss": None, "position_volume_lots": None},
        "le côté et le volume",
    ),
    # mandat
    (mandate, {"issued_at": NOW + timedelta(days=400)}, "émis après sa fin"),
    (
        mandate,
        {
            "mode": TradingMode.REAL,
            "account_refs": ("xm-real-test",),
            "limits": RiskLimits(risk_per_trade=Decimal("0.02")),
            "loss_budget": LossBudget(total_usd=Decimal("300")),
            "allowed_approaches": (Approach.ACCEPTANCE_TEST,),
        },
        "recette sont interdits en réel",
    ),
    # certificat
    (certificate, {"expires_at": NOW - timedelta(days=1)}, "dates incohérentes"),
    (certificate, {"edge_lower_bound_r": Decimal("0.30")}, "borne basse"),
    (certificate, {"max_risk_per_trade": Decimal("0.60")}, "plafond absolu"),
]


@pytest.mark.parametrize(("factory", "over", "reason"), CASES, ids=lambda v: getattr(v, "__name__", None))
def test_invalid_contract_is_refused_with_its_reason(
    factory: Callable[..., BaseModel], over: dict[str, Any], reason: str
) -> None:
    with pytest.raises(ValidationError, match=reason):
        factory(**over)


def _risk(**over: Any) -> RiskDecision:
    base: dict[str, Any] = dict(
        decision_id=uuid4(),
        intent_id=uuid4(),
        decided_at=NOW,
        status=RiskDecisionStatus.APPROVED,
        mandate_id="m1-demo",
        mandate_version=1,
        volume_lots=Decimal("0.01"),
        risk_amount=Decimal("2"),
        risk_fraction=Decimal("0.02"),
        margin_required=Decimal("10"),
        ledger_equity_before=Decimal("100"),
        checks=(OK,),
    )
    base.update(over)
    return RiskDecision.model_validate(base)


def test_risk_decisions_are_consistent() -> None:
    assert _risk().volume_lots == Decimal("0.01")
    with pytest.raises(ValidationError, match="ne peut contenir"):
        _risk(checks=(OK, KO))
    with pytest.raises(ValidationError, match="volume, risque"):
        _risk(margin_required=None)
    with pytest.raises(ValidationError, match="pas de volume"):
        _risk(status=RiskDecisionStatus.REJECTED, checks=(KO,))
    with pytest.raises(ValidationError, match="au moins une règle"):
        _risk(status=RiskDecisionStatus.REJECTED, volume_lots=None)


def test_compliance_decisions_are_consistent() -> None:
    def make(status: ComplianceStatus, checks: tuple[CheckResult, ...], **over: Any) -> ContractModel:
        return ComplianceDecision(
            decision_id=uuid4(), intent_id=uuid4(), decided_at=NOW, status=status, checks=checks, **over
        )

    assert make(ComplianceStatus.ALLOWED, (OK,))
    assert make(ComplianceStatus.DELAYED, (OK,), not_before=NOW + timedelta(seconds=5))
    with pytest.raises(ValidationError, match="au moins une règle"):
        make(ComplianceStatus.REJECTED, (OK,))
    with pytest.raises(ValidationError, match="ne peut contenir"):
        make(ComplianceStatus.ALLOWED, (KO,))
    with pytest.raises(ValidationError, match="not_before"):
        make(ComplianceStatus.DELAYED, (OK,))


def test_execution_reports_carry_their_mode_origin_and_fill() -> None:
    def report(**over: Any) -> ExecutionReport:
        base: dict[str, Any] = dict(
            report_id=uuid4(),
            command_id=uuid4(),
            reported_at=NOW,
            account_ref="xm-demo-a",
            mode=TradingMode.DEMO,
            status=CommandStatus.FILLED,
            fill_price=Decimal("4550"),
            filled_volume_lots=Decimal("0.01"),
            data_origin=DataOrigin.SIMULATED,
        )
        base.update(over)
        return ExecutionReport.model_validate(base)

    assert report().status is CommandStatus.FILLED
    with pytest.raises(ValidationError, match="data_origin"):
        report(data_origin=DataOrigin.XM_REAL)
    with pytest.raises(ValidationError, match="prix et volume"):
        report(status=CommandStatus.PARTIALLY_FILLED, filled_volume_lots=None)
