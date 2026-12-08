"""Grand livre des budgets d'IA (ADR 0037 § 4) : réservation atomique, régularisation unique, dépassement imputé tel
quel, budgets du laboratoire figés, alerte unique à 80 %, reconstruction depuis le journal des appels."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest

from traderia.core.contracts import DataOrigin
from traderia.core.contracts.models import ModelBudgetPolicy, ModelCallRecord
from traderia.models_gateway.budget import (
    BudgetAlert,
    BudgetRegistrationError,
    BudgetScope,
    InMemoryBudgetLedger,
)
from traderia.models_gateway.caps import ModelSpendAuthorization

pytestmark = pytest.mark.unit

DAY = date(2026, 12, 7)
D = DAY.isoformat()
SCOPE = BudgetScope(day=DAY, role="TRADE_DECISION")
AUTHORIZED = ModelSpendAuthorization(
    paid_daily_usd_authorized=Decimal("1000"), decided_on=DAY, decided_by="OWNER", note="tests"
)


def ledger(alerts: list[BudgetAlert] | None = None, **over: Any) -> InMemoryBudgetLedger:
    base: dict[str, Any] = dict(policy_version=1, per_request_max_usd=Decimal("1"), global_daily_usd=Decimal("10"))
    base.update(over)
    return InMemoryBudgetLedger(
        ModelBudgetPolicy.model_validate(base),
        AUTHORIZED,
        on_alert=alerts.append if alerts is not None else None,
    )


def test_reserve_then_settle_charges_the_actual_cost() -> None:
    book = ledger()
    rid = uuid4()
    assert book.reserve(rid, SCOPE, Decimal("2")) is None
    assert book.committed(("global", D)) == Decimal("2") and book.pending_reservations() == 1
    book.settle(rid, Decimal("0.5"))
    assert book.committed(("global", D)) == Decimal("0.5") and book.spent(("role", "TRADE_DECISION", D)) == Decimal(
        "0.5"
    )
    assert book.pending_reservations() == 0


def test_a_reservation_is_settled_once_and_ids_are_not_reused() -> None:
    book = ledger()
    rid = uuid4()
    book.reserve(rid, SCOPE, Decimal("1"))
    book.settle(rid, Decimal("1"))
    with pytest.raises(ValueError, match="déjà régularisée"):
        book.settle(rid, Decimal("1"))
    with pytest.raises(ValueError, match="déjà utilisé"):
        book.reserve(rid, SCOPE, Decimal("1"))
    with pytest.raises(ValueError, match="inconnue"):
        book.settle(uuid4(), Decimal("0"))


def test_negative_amounts_are_refused() -> None:
    book = ledger()
    with pytest.raises(ValueError, match="négative"):
        book.reserve(uuid4(), SCOPE, Decimal("-1"))
    rid = uuid4()
    book.reserve(rid, SCOPE, Decimal("1"))
    with pytest.raises(ValueError, match="négatif"):
        book.settle(rid, Decimal("-1"))


def test_refusal_names_the_cap_and_reserves_nothing() -> None:
    book = ledger(per_role_daily_usd={"TRADE_DECISION": Decimal("1")})
    refused = book.reserve(uuid4(), SCOPE, Decimal("1.5"))
    assert refused is not None and refused.key == ("role", "TRADE_DECISION", D)
    assert book.committed(("global", D)) == 0 and book.pending_reservations() == 0


def test_overrun_is_charged_as_observed() -> None:
    book = ledger(global_daily_usd=Decimal("1"), per_request_max_usd=Decimal("1"))
    rid = uuid4()
    book.reserve(rid, SCOPE, Decimal("1"))
    book.settle(rid, Decimal("1.2"))
    assert book.spent(("global", D)) == Decimal("1.2")
    assert book.reserve(uuid4(), SCOPE, Decimal("0.01")) is not None


def test_lab_budget_is_fixed_at_registration_and_unregistered_lab_is_refused() -> None:
    book = ledger()
    lab = uuid4()
    lab_scope = BudgetScope(day=DAY, role="RESEARCH", lab_experiment_id=lab)
    assert book.reserve(uuid4(), lab_scope, Decimal("0.1")) is not None
    book.register_lab_experiment(lab, Decimal("1"))
    book.register_lab_experiment(lab, Decimal("1"))  # idempotent
    with pytest.raises(BudgetRegistrationError):
        book.register_lab_experiment(lab, Decimal("2"))
    with pytest.raises(BudgetRegistrationError):
        book.register_lab_experiment(uuid4(), Decimal("-1"))
    assert book.reserve(uuid4(), lab_scope, Decimal("0.6")) is None
    other_day = BudgetScope(day=date(2026, 12, 8), role="RESEARCH", lab_experiment_id=lab)
    assert book.reserve(uuid4(), other_day, Decimal("0.6")) is not None  # plafond sur toute la vie de l'expérience


def test_shadow_budget_zero_refuses_every_shadow_call() -> None:
    book = ledger()
    assert book.reserve(uuid4(), BudgetScope(day=DAY, role="TRADE_DECISION", shadow=True), Decimal("0")) is not None


def test_alert_is_emitted_once_per_cap() -> None:
    alerts: list[BudgetAlert] = []
    book = ledger(alerts, global_daily_usd=Decimal("10"))
    for amount in ("7", "1", "1"):
        book.reserve(uuid4(), SCOPE, Decimal(amount))
    global_alerts = [a for a in alerts if a.key == ("global", D)]
    assert len(global_alerts) == 1 and global_alerts[0].fraction == Decimal("0.8")


def _record(cost: str, **over: Any) -> ModelCallRecord:
    base: dict[str, Any] = dict(
        call_id=uuid4(),
        request_id=uuid4(),
        attempt=1,
        started_at=datetime(2026, 12, 7, 10, tzinfo=UTC),
        finished_at=datetime(2026, 12, 7, 10, tzinfo=UTC),
        role="TRADE_DECISION",
        model_ref="fake/primary",
        endpoint_family="fake",
        model_knowledge_cutoff=None,
        status="OK",
        billing="BILLED",
        data_classes=("PUBLIC_MARKET",),
        data_origin=DataOrigin.SIMULATED,
        temporal_mode="PROSPECTIVE",
        request_sha256="a" * 64,
        parameters_sha256="b" * 64,
        reserved_usd=Decimal(cost),
        cost_usd=Decimal(cost),
    )
    base.update(over)
    return ModelCallRecord.model_validate(base)


def test_restore_rebuilds_consumption_from_the_call_journal() -> None:
    alerts: list[BudgetAlert] = []
    book = ledger(alerts)
    lab = uuid4()
    book.register_lab_experiment(lab, Decimal("1"))
    book.restore(
        [
            _record("8"),
            _record("0.5", role="RESEARCH", lab_experiment_id=lab),
            _record("0", billing="NOT_BILLED", status="PROVIDER_ERROR"),
        ]
    )
    assert book.spent(("global", D)) == Decimal("8.5") and book.spent(("lab", str(lab))) == Decimal("0.5")
    book.reserve(uuid4(), SCOPE, Decimal("0.1"))
    assert not [a for a in alerts if a.key == ("global", D)]  # déjà signalée avant le redémarrage
    assert book.reserve(uuid4(), SCOPE, Decimal("2")) is not None


def test_restore_refuses_a_ledger_already_in_use() -> None:
    book = ledger()
    book.reserve(uuid4(), SCOPE, Decimal("1"))
    with pytest.raises(ValueError, match="déjà utilisé"):
        book.restore([_record("1")])


def test_in_memory_ledger_is_not_durable() -> None:
    assert ledger().durable is False


def test_lab_budget_registration_accepts_zero_and_refuses_any_different_amount() -> None:
    book = ledger()
    lab = uuid4()
    book.register_lab_experiment(lab, Decimal("1"))
    with pytest.raises(BudgetRegistrationError):
        book.register_lab_experiment(lab, Decimal("0.5"))  # ni hausse ni baisse : le plafond suit la spec hachée
    no_model = uuid4()
    book.register_lab_experiment(no_model, Decimal("0"))  # expérience sans appel de modèle
    scope = BudgetScope(day=DAY, role="RESEARCH", lab_experiment_id=no_model)
    assert book.reserve(uuid4(), scope, Decimal("0")) is not None
    assert book.reserve(uuid4(), scope, Decimal("0.01")) is not None
