"""Budget global de perte du réel et vue consolidée des expériences A, B et C (ADR 0030)."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
import yaml
from pydantic import ValidationError

from tests.factories import NOW, mandate
from traderia.core.contracts import (
    Approach,
    CostCategory,
    CostEntry,
    CostScope,
    DataOrigin,
    ExperimentMode,
    GlobalLossBudget,
    GlobalLossBudgetState,
    LossBudget,
    Mandate,
    MandateLossConsumption,
    PortfolioReport,
    RiskLimits,
    TradingExperimentResult,
    TradingMode,
    global_loss_budget_change_is_tightening,
    real_loss_budget_refusals,
)
from traderia.core.contracts.documents import SIGNER_ROLE_BY_DOC_TYPE

# --- budget global du réel -------------------------------------------------------------------------------------


def budget(**over: Any) -> GlobalLossBudget:
    base: dict[str, Any] = dict(
        budget_id="owner-real-loss",
        version=1,
        issued_at=NOW - timedelta(days=1),
        valid_from=NOW,
        total_usd=Decimal("300"),
    )
    base.update(over)
    return GlobalLossBudget.model_validate(base)


def real(account: str, total: str | None, mandate_id: str = "real-a") -> Mandate:
    return mandate(
        mandate_id=mandate_id,
        mode=TradingMode.REAL,
        account_refs=(account,),
        limits=RiskLimits(risk_per_trade=Decimal("0.02")),
        loss_budget=LossBudget(total_usd=None if total is None else Decimal(total)),
    )


def test_global_budget_is_signed_by_the_owner_key() -> None:
    assert SIGNER_ROLE_BY_DOC_TYPE["GlobalLossBudget"] == "owner"


def test_global_budget_versions_chain_strictly() -> None:
    with pytest.raises(ValidationError, match="version 1"):
        budget(version=2)
    with pytest.raises(ValidationError, match="précédente"):
        budget(version=3, supersedes_version=1)
    assert budget(version=2, supersedes_version=1).version == 2


def test_real_mandate_without_a_global_budget_is_refused() -> None:
    assert real_loss_budget_refusals(None, [real("xm-real-1", "100")]) == (
        "mandat réel sans budget global de perte signé par le propriétaire",
    )


def test_demo_mandates_never_need_a_global_budget() -> None:
    assert real_loss_budget_refusals(None, [mandate(), mandate(account_refs=("xm-demo-b",))]) == ()


def test_real_mandates_within_the_global_budget_are_admitted() -> None:
    mandates = [real("xm-real-1", "100", "real-a"), real("xm-real-2", "200", "real-b")]
    assert real_loss_budget_refusals(budget(), mandates) == ()


def test_creating_more_mandates_cannot_multiply_the_owner_limit() -> None:
    mandates = [real(f"xm-real-{i}", "100", f"real-{i}") for i in range(4)]
    assert real_loss_budget_refusals(budget(), mandates) == (
        "la somme des budgets des mandats réels dépasse le budget global de perte",
    )


def test_a_single_mandate_above_the_global_budget_is_refused() -> None:
    reasons = real_loss_budget_refusals(budget(), [real("xm-real-1", "301")])
    assert "un budget de mandat dépasse le budget global de perte" in reasons


def test_one_real_account_carries_one_real_mandate() -> None:
    mandates = [real("xm-real-1", "50", "real-a"), real("xm-real-1", "50", "real-b")]
    assert real_loss_budget_refusals(budget(), mandates) == ("un compte réel porte plusieurs mandats réels",)


def test_real_mandate_cannot_skip_its_own_budget_even_if_constructed() -> None:
    # Le contrat Mandate le refuse déjà ; la vérification globale le refuse aussi pour un objet non validé.
    unchecked = Mandate.model_construct(**{**real("xm-real-1", "100").__dict__, "loss_budget": LossBudget()})
    assert "mandat réel sans budget total de perte" in real_loss_budget_refusals(budget(), [unchecked])


def test_only_lowering_the_global_budget_is_immediate() -> None:
    assert global_loss_budget_change_is_tightening(budget(), budget(version=2, supersedes_version=1, total_usd=200))
    assert not global_loss_budget_change_is_tightening(budget(), budget(version=2, supersedes_version=1, total_usd=400))
    assert not global_loss_budget_change_is_tightening(budget(), budget(budget_id="other", total_usd=100))
    assert not global_loss_budget_change_is_tightening(
        budget(), budget(version=2, supersedes_version=1, valid_from=NOW - timedelta(days=1))
    )


def consumption(mandate_id: str, consumed: str, *, open_risk: str = "0", active: bool = True) -> MandateLossConsumption:
    return MandateLossConsumption(
        mandate_id=mandate_id,
        account_ref=f"xm-{mandate_id}",
        loss_budget_consumed=Decimal(consumed),
        open_risk=Decimal(open_risk),
        active=active,
    )


def state(*mandates: MandateLossConsumption, **over: Any) -> GlobalLossBudgetState:
    base: dict[str, Any] = dict(
        budget_id="owner-real-loss", budget_version=1, as_of=NOW, total_usd=Decimal("300"), mandates=mandates
    )
    base.update(over)
    return GlobalLossBudgetState.model_validate(base)


def test_global_consumption_sums_every_real_mandate_including_closed_ones() -> None:
    s = state(consumption("real-a", "120"), consumption("real-b", "50", active=False), consumption("real-c", "0"))
    assert s.consumed == Decimal("170")
    assert s.remaining == Decimal("130")
    assert not s.entries_locked


def test_open_risk_reduces_the_global_headroom() -> None:
    s = state(consumption("real-a", "100", open_risk="20"), consumption("real-b", "0", open_risk="15"))
    assert s.headroom == Decimal("165")


def test_reaching_the_global_budget_requires_the_lock() -> None:
    with pytest.raises(ValidationError, match="verrou exhausted_at"):
        state(consumption("real-a", "200"), consumption("real-b", "100"))
    locked = state(consumption("real-a", "200"), consumption("real-b", "100"), exhausted_at=NOW)
    assert locked.entries_locked


def test_lock_cannot_be_dated_after_the_state() -> None:
    with pytest.raises(ValidationError, match="postérieur"):
        state(exhausted_at=NOW + timedelta(seconds=1))


def test_a_mandate_is_counted_once_in_the_global_budget() -> None:
    with pytest.raises(ValidationError, match="qu'une fois"):
        state(consumption("real-a", "10"), consumption("real-a", "10"))


# --- expériences de démo A, B et C ---------------------------------------------------------------------------------

MANDATES_DIR = Path(__file__).resolve().parents[2] / "config" / "demo" / "mandates"
EXPERIMENTS = {
    "m1-demo": ("xm-demo-a", Approach.DETERMINISTIC),
    "hybrid-demo": ("xm-demo-b", Approach.HYBRID),
    "agent-demo": ("xm-demo-c", Approach.AGENT),
}


def test_three_independent_demo_experiments_have_their_own_account_capital_and_budget() -> None:
    found = {}
    for path in MANDATES_DIR.glob("*.example.yaml"):
        m = Mandate.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))
        if m.mandate_id in EXPERIMENTS:
            found[m.mandate_id] = m
    assert set(found) == set(EXPERIMENTS)
    for mandate_id, (account, approach) in EXPERIMENTS.items():
        m = found[mandate_id]
        assert m.account_refs == (account,)
        assert m.allowed_approaches == (approach,)
        assert m.cycle.capital_reference == Decimal("100")
        assert m.loss_budget.total_usd == Decimal("100"), "budget de perte confirmé par le propriétaire"
    accounts = [a for m in found.values() for a in m.account_refs]
    assert len(accounts) == len(set(accounts)), "aucun compte partagé entre expériences"


# --- vue consolidée ------------------------------------------------------------------------------------------------

START = NOW - timedelta(days=30)


def cost(amount: str, scope: CostScope, experiment: str | None = None, **over: Any) -> CostEntry:
    base: dict[str, Any] = dict(
        cost_id=uuid4(),
        category=CostCategory.AI_MODEL if scope is CostScope.EXPERIMENT else CostCategory.INFRASTRUCTURE,
        scope=scope,
        experiment_id=experiment,
        period_start=START,
        period_end=NOW,
        amount_usd=Decimal(amount),
        source="facture",
    )
    base.update(over)
    return CostEntry.model_validate(base)


def result(experiment: str, account: str, approach: Approach, pnl: str, direct: str = "0", **over: Any) -> Any:
    base: dict[str, Any] = dict(
        experiment_id=experiment,
        campaign_id="cc-2027q1",
        mode=ExperimentMode.CONTROLLED_COMPARISON,
        approach=approach,
        mandate_id=f"{experiment}-mandate",
        account_ref=account,
        capital_reference=Decimal("100"),
        trading_result=Decimal(pnl),
        unrealized_end=Decimal("0"),
        max_drawdown=Decimal("12"),
        loss_budget_total=Decimal("100"),
        loss_budget_consumed=max(Decimal("0"), -Decimal(pnl)),
        trades=40,
        direct_costs_usd=Decimal(direct),
        data_origin=DataOrigin.XM_DEMO,
    )
    base.update(over)
    return TradingExperimentResult.model_validate(base)


def report(experiments: tuple[TradingExperimentResult, ...], costs: tuple[CostEntry, ...]) -> PortfolioReport:
    return PortfolioReport(
        report_id=uuid4(), generated_at=NOW, period_start=START, period_end=NOW, experiments=experiments, costs=costs
    )


def abc(direct_c: str = "30") -> tuple[TradingExperimentResult, ...]:
    return (
        result("trader-a", "xm-demo-a", Approach.DETERMINISTIC, "12"),
        result("trader-b", "xm-demo-b", Approach.HYBRID, "-40", direct="5"),
        result("trader-c", "xm-demo-c", Approach.AGENT, "25", direct=direct_c),
    )


def test_consolidated_report_counts_shared_costs_once() -> None:
    costs = (
        cost("5", CostScope.EXPERIMENT, "trader-b"),
        cost("30", CostScope.EXPERIMENT, "trader-c"),
        cost("40", CostScope.SHARED),
        cost("15", CostScope.SHARED, category=CostCategory.SUBSCRIPTION),
    )
    r = report(abc(), costs)
    assert r.trading_result == Decimal("-3")
    assert (r.direct_costs, r.shared_costs, r.total_costs) == (Decimal("35"), Decimal("55"), Decimal("90"))
    assert r.net_project_result == Decimal("-93")
    assert r.costs_by_category() == {
        CostCategory.SUBSCRIPTION: Decimal("15"),
        CostCategory.AI_MODEL: Decimal("35"),
        CostCategory.INFRASTRUCTURE: Decimal("40"),
    }
    assert [e.result_after_direct_costs for e in r.experiments] == [Decimal("12"), Decimal("-45"), Decimal("-5")]
    assert r.data_origin is DataOrigin.XM_DEMO


def test_a_loss_on_one_experiment_does_not_touch_the_others() -> None:
    r = report(abc(direct_c="0"), (cost("5", CostScope.EXPERIMENT, "trader-b"),))
    b = next(e for e in r.experiments if e.experiment_id == "trader-b")
    others = [e for e in r.experiments if e.experiment_id != "trader-b"]
    assert b.loss_budget_consumed == Decimal("40")
    assert all(e.loss_budget_consumed == 0 and e.capital_reference == Decimal("100") for e in others)


def test_the_same_cost_entry_cannot_be_counted_twice() -> None:
    shared = cost("40", CostScope.SHARED)
    with pytest.raises(ValidationError, match="qu'une fois"):
        report(abc(direct_c="0")[:1], (shared, shared))


def test_direct_costs_must_match_the_cost_entries() -> None:
    with pytest.raises(ValidationError, match="somme de ses écritures"):
        report(
            abc(direct_c="31"),
            (cost("5", CostScope.EXPERIMENT, "trader-b"), cost("30", CostScope.EXPERIMENT, "trader-c")),
        )


def test_direct_cost_names_one_experiment_and_shared_cost_none() -> None:
    with pytest.raises(ValidationError, match="coût direct nomme"):
        cost("1", CostScope.EXPERIMENT)
    with pytest.raises(ValidationError, match="coût direct nomme"):
        cost("1", CostScope.SHARED, "trader-a")
    with pytest.raises(ValidationError, match="period_end"):
        cost("1", CostScope.SHARED, period_end=START - timedelta(seconds=1))


def test_cost_period_may_be_instantaneous_for_one_model_call() -> None:
    """ADR 0037 : une écriture par appel de modèle, de période égale à la durée de l'appel (éventuellement nulle)."""
    assert cost("1", CostScope.SHARED, period_end=START).period_end == START


def test_lab_cost_names_its_lab_experiment_only() -> None:
    lab_id = uuid4()
    entry = cost("2", CostScope.LAB_EXPERIMENT, lab_experiment_id=lab_id, category=CostCategory.AI_MODEL)
    assert entry.lab_experiment_id == lab_id
    with pytest.raises(ValidationError, match="laboratoire"):
        cost("2", CostScope.LAB_EXPERIMENT, category=CostCategory.AI_MODEL)
    with pytest.raises(ValidationError, match="laboratoire"):
        cost("2", CostScope.EXPERIMENT, "trader-c", lab_experiment_id=lab_id)
    with pytest.raises(ValidationError, match="coût direct nomme"):
        cost("2", CostScope.LAB_EXPERIMENT, "trader-c", lab_experiment_id=lab_id)


def test_model_call_reference_only_on_ai_costs() -> None:
    assert cost("1", CostScope.EXPERIMENT, "trader-c", model_call_id=uuid4()).model_call_id is not None
    with pytest.raises(ValidationError, match="model_call_id"):
        cost("1", CostScope.SHARED, category=CostCategory.INFRASTRUCTURE, model_call_id=uuid4())


def test_lab_costs_count_once_in_the_project_total() -> None:
    lab = cost("7", CostScope.LAB_EXPERIMENT, lab_experiment_id=uuid4(), category=CostCategory.AI_MODEL)
    r = report(abc(direct_c="0"), (cost("5", CostScope.EXPERIMENT, "trader-b"), lab, cost("40", CostScope.SHARED)))
    assert r.lab_costs == Decimal("7")
    assert r.total_costs == Decimal("52")
    assert r.direct_costs == Decimal("5")


def test_direct_cost_must_target_an_experiment_of_the_report() -> None:
    with pytest.raises(ValidationError, match="expérience du rapport"):
        report(abc(direct_c="0")[:1], (cost("5", CostScope.EXPERIMENT, "trader-z"),))


def test_cost_outside_the_report_period_is_refused() -> None:
    late = cost("5", CostScope.SHARED, period_end=NOW + timedelta(days=1))
    with pytest.raises(ValidationError, match="période incluse"):
        PortfolioReport(
            report_id=uuid4(),
            generated_at=NOW + timedelta(days=2),
            period_start=START,
            period_end=NOW,
            experiments=abc(direct_c="0")[:1],
            costs=(late,),
        )


def test_report_never_mixes_demo_and_real_nor_shares_accounts() -> None:
    a, b, _ = abc(direct_c="0")
    with pytest.raises(ValidationError, match="provenances"):
        report((a, result("trader-r", "xm-real-1", Approach.DETERMINISTIC, "1", data_origin=DataOrigin.XM_REAL)), ())
    with pytest.raises(ValidationError, match="propre compte"):
        report((a, result("trader-x", "xm-demo-a", Approach.HYBRID, "1")), ())
    with pytest.raises(ValidationError, match="qu'une fois"):
        report((a, a), ())
    with pytest.raises(ValidationError, match="ordre attendu"):
        PortfolioReport(report_id=uuid4(), generated_at=START, period_start=START, period_end=NOW, experiments=(b,))


def test_report_never_mixes_campaigns_or_modes() -> None:
    a, _, _ = abc(direct_c="0")
    lab = result("lab-x", "xm-demo-lab", Approach.HYBRID, "3", campaign_id="lab", mode=ExperimentMode.FREE_RESEARCH)
    with pytest.raises(ValidationError, match="seule campagne"):
        report((a, lab), ())
    r = report((a,), ())
    assert (r.campaign_id, r.mode) == ("cc-2027q1", ExperimentMode.CONTROLLED_COMPARISON)
