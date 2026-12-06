"""Campagnes d'expérimentation : comparaison contrôlée A/B/C et recherche libre (ADR 0031)."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic import ValidationError

from tests.factories import NOW, mandate
from traderia.core.contracts import (
    Approach,
    CampaignParticipant,
    ExperimentCampaign,
    ExperimentMode,
    Mandate,
    RiskLimits,
    campaign_refusals,
    mandate_comparability_differences,
)

CONFIG = Path(__file__).resolve().parents[2] / "config"
TRADERS = (
    ("trader-a", Approach.DETERMINISTIC, "xm-demo-a", "m-a"),
    ("trader-b", Approach.HYBRID, "xm-demo-b", "m-b"),
    ("trader-c", Approach.AGENT, "xm-demo-c", "m-c"),
)


def load_mandate(name: str) -> Mandate:
    return Mandate.model_validate(yaml.safe_load((CONFIG / "demo" / "mandates" / name).read_text(encoding="utf-8")))


def load_campaign(name: str) -> ExperimentCampaign:
    data = yaml.safe_load((CONFIG / "demo" / "experiments" / name).read_text(encoding="utf-8"))
    return ExperimentCampaign.model_validate(data)


def abc_mandates(**over_c: Any) -> list[Mandate]:
    return [
        mandate(
            mandate_id=mid, account_refs=(acc,), allowed_approaches=(appr,), **(over_c if pid == "trader-c" else {})
        )
        for pid, appr, acc, mid in TRADERS
    ]


def campaign(mode: ExperimentMode = ExperimentMode.CONTROLLED_COMPARISON, **over: Any) -> ExperimentCampaign:
    base: dict[str, Any] = dict(
        campaign_id="cc-test",
        version=1,
        mode=mode,
        title="test",
        starts_at=NOW,
        ends_at=NOW + timedelta(days=90),
        account_type="ultra-low-micro",
        cost_model_version="1.0.0",
        evaluation_windows_sha256="e" * 64,
        participants=tuple(
            CampaignParticipant(participant_id=pid, approach=appr, account_ref=acc, mandate_id=mid, mandate_version=1)
            for pid, appr, acc, mid in TRADERS
        ),
    )
    base.update(over)
    return ExperimentCampaign.model_validate(base)


def test_example_abc_mandates_have_identical_conditions() -> None:
    mandates = [load_mandate(f"{n}.example.yaml") for n in ("m1-demo", "hybrid-demo", "agent-demo")]
    assert mandate_comparability_differences(mandates) == ()
    assert {m.allowed_approaches for m in mandates} == {
        (a,) for a in (Approach.DETERMINISTIC, Approach.HYBRID, Approach.AGENT)
    }
    assert all(m.cycle.kind.value == "CONTINUOUS" and m.loss_budget.total_usd == Decimal("100") for m in mandates)


def test_example_controlled_campaign_is_admitted_with_the_example_mandates() -> None:
    cc = load_campaign("controlled-comparison.example.yaml")
    mandates = [load_mandate(f"{n}.example.yaml") for n in ("m1-demo", "hybrid-demo", "agent-demo")]
    assert cc.mode is ExperimentMode.CONTROLLED_COMPARISON
    assert campaign_refusals([cc], mandates) == ()
    windows = (CONFIG / "control" / "evaluation_windows.yaml").read_bytes()
    assert cc.evaluation_windows_sha256 == hashlib.sha256(windows).hexdigest(), "fenêtres d'évaluation tracées"


def test_example_free_research_is_isolated_from_the_controlled_comparison() -> None:
    cc = load_campaign("controlled-comparison.example.yaml")
    lab = load_campaign("free-research.example.yaml")
    assert lab.mode is ExperimentMode.FREE_RESEARCH
    assert {p.account_ref for p in lab.participants}.isdisjoint({p.account_ref for p in cc.participants})


def test_comparison_only_differs_by_decision_intelligence() -> None:
    assert mandate_comparability_differences(abc_mandates()) == ()
    assert mandate_comparability_differences(abc_mandates(limits=RiskLimits(risk_per_trade=Decimal("0.03")))) == (
        "limits",
    )
    # stratégies propres autorisées : l'harmonisation n'impose pas les mêmes décisions
    a, b, c = abc_mandates()
    a = a.model_copy(update={"allowed_strategies": ("xau-orb",)})
    assert mandate_comparability_differences([a, b, c]) == ()


def test_controlled_campaign_refuses_unequal_mandates() -> None:
    reasons = campaign_refusals([campaign()], abc_mandates(limits=RiskLimits(risk_per_trade=Decimal("0.05"))))
    assert reasons == ("cc-test : conditions différentes (limits)",)


def test_controlled_campaign_needs_exactly_a_b_and_c() -> None:
    two = campaign().participants[:2]
    with pytest.raises(ValidationError, match="exactement A"):
        campaign(participants=two)
    assert campaign(ExperimentMode.FREE_RESEARCH, participants=two).mode is ExperimentMode.FREE_RESEARCH


def test_campaign_refuses_shared_accounts_and_acceptance_orders() -> None:
    p = campaign().participants
    dup = (p[0], p[1], p[2].model_copy(update={"account_ref": "xm-demo-a"}))
    with pytest.raises(ValidationError, match="propre compte"):
        campaign(participants=dup)
    test_order = (p[0].model_copy(update={"approach": Approach.ACCEPTANCE_TEST}),)
    with pytest.raises(ValidationError, match="recette"):
        campaign(ExperimentMode.FREE_RESEARCH, participants=test_order)
    with pytest.raises(ValidationError, match="ends_at"):
        campaign(ends_at=NOW)


def test_simultaneous_campaigns_never_share_an_account() -> None:
    lab = campaign(
        ExperimentMode.FREE_RESEARCH, campaign_id="lab", participants=campaign().participants[:1], ends_at=None
    )
    reasons = campaign_refusals([campaign(), lab], abc_mandates())
    assert "comptes partagés entre campagnes simultanées : cc-test et lab" in reasons
    later = lab.model_copy(update={"starts_at": NOW + timedelta(days=90)})
    assert not any("partagés" in r for r in campaign_refusals([campaign(), later], abc_mandates()))


def test_campaign_cites_existing_mandates_for_the_right_account_and_approach() -> None:
    a, b, c = abc_mandates()
    reasons = campaign_refusals([campaign()], [a, b])
    assert reasons == ("cc-test : mandat m-c v1 introuvable",)
    wrong = c.model_copy(update={"account_refs": ("xm-demo-z",)})
    assert "cc-test : le mandat m-c ne vise pas ce compte ou cette approche" in campaign_refusals(
        [campaign()], [a, b, wrong]
    )
