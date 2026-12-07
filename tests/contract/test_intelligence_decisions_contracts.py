"""Brouillons v0 de l'intelligence financière et de la mémoire décisionnelle (jalon 3.1, gel avant le 3.6).

Exigences de la coordination : provenance obligatoire, instants de disponibilité explicites, aucune anticipation dans
un instantané, décision écrite une fois et suites en ajout seul, citations des modèles avec date de connaissance.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from pydantic import ValidationError

from traderia.core.contracts import Approach, CheckResult, DataOrigin, TradingMode
from traderia.core.contracts.decisions import AgentDecision, ConsideredOption, DecisionOutcome, ModelUse
from traderia.core.contracts.intelligence import FactSubject, IntelligenceFact, IntelligenceSnapshot

pytestmark = pytest.mark.contract

NOW = datetime(2026, 12, 7, 12, 0, tzinfo=UTC)
SHA = "b" * 64
EURUSD = FactSubject(scope="SYMBOL", symbol="EURUSD")


def fact(**over: Any) -> IntelligenceFact:
    base: dict[str, Any] = dict(
        fact_id=uuid4(),
        kind="TECHNICAL",
        subject=EURUSD,
        name="atr-14-h1",
        status="OBSERVED",
        value={"atr": 0.0012},
        observed_at=NOW - timedelta(hours=1),
        available_at=NOW - timedelta(minutes=59),
        valid_until=NOW + timedelta(hours=1),
        data_origin=DataOrigin.SIMULATED,
    )
    base.update(over)
    return IntelligenceFact.model_validate(base)


def test_subject_names_exactly_its_scope() -> None:
    assert FactSubject(scope="MARKET").symbol is None
    with pytest.raises(ValidationError, match="sujet"):
        FactSubject(scope="SYMBOL")
    with pytest.raises(ValidationError, match="sujet"):
        FactSubject(scope="CURRENCY", currency="USD", symbol="EURUSD")


def test_missing_conflicting_and_estimated_facts_are_explicit() -> None:
    missing = fact(status="MISSING", value=None, reason="calendrier indisponible")
    assert missing.value is None
    with pytest.raises(ValidationError, match="motivé"):
        fact(status="MISSING", value=None)
    with pytest.raises(ValidationError, match="conflit"):
        fact(status="CONFLICTING", reason="deux sources divergent")
    assert fact(status="CONFLICTING", reason="divergence", conflicts_with=(uuid4(),)).conflicts_with
    with pytest.raises(ValidationError, match="confiance"):
        fact(status="ESTIMATED")
    with pytest.raises(ValidationError, match="valeur"):
        fact(value=None)


def test_news_is_always_untrusted() -> None:
    with pytest.raises(ValidationError, match="untrusted"):
        fact(kind="NEWS")
    assert fact(kind="NEWS", untrusted=True).untrusted


def test_fact_usable_only_between_availability_and_expiry() -> None:
    f = fact()
    assert not f.usable_at(f.available_at - timedelta(seconds=1))
    assert f.usable_at(f.available_at)
    assert not f.usable_at(f.valid_until)
    with pytest.raises(ValidationError, match="valid_until"):
        fact(valid_until=NOW - timedelta(hours=2))


def test_snapshot_refuses_lookahead_and_undeclared_origins() -> None:
    future = fact(available_at=NOW + timedelta(minutes=5), valid_until=NOW + timedelta(hours=2))
    with pytest.raises(ValidationError, match="anticipation"):
        IntelligenceSnapshot(snapshot_id=uuid4(), as_of=NOW, facts=(future,), input_origins=(DataOrigin.SIMULATED,))
    external = fact(data_origin=DataOrigin.EXTERNAL_HISTORICAL)
    with pytest.raises(ValidationError, match="input_origins"):
        IntelligenceSnapshot(snapshot_id=uuid4(), as_of=NOW, facts=(external,), input_origins=(DataOrigin.SIMULATED,))
    snap = IntelligenceSnapshot(
        snapshot_id=uuid4(),
        as_of=NOW,
        facts=(fact(), external),
        input_origins=(DataOrigin.SIMULATED, DataOrigin.EXTERNAL_HISTORICAL),
    )
    assert snap.data_origin is DataOrigin.SIMULATED
    assert len(snap.content_sha256()) == 64


# --- mémoire décisionnelle ------------------------------------------------------------------------------------------


def decision(**over: Any) -> AgentDecision:
    base: dict[str, Any] = dict(
        decision_id=uuid4(),
        decided_at=NOW,
        approach=Approach.AGENT,
        experiment_id="trader-c",
        account_ref="sim-agent-c",
        mode=TradingMode.DEMO,
        action="ABSTAIN",
        snapshot_id=uuid4(),
        snapshot_sha256=SHA,
        rationale="Spread trop large et calendrier manquant : abstention.",
        prompt_version="0.1.0",
        config_sha256=SHA,
        input_origins=(DataOrigin.SIMULATED,),
    )
    base.update(over)
    return AgentDecision.model_validate(base)


def option(chosen: bool, **over: Any) -> ConsideredOption:
    base: dict[str, Any] = dict(option_id="breakout-eurusd", chosen=chosen, symbol="EURUSD")
    if not chosen:
        base["rejection_reason"] = "coût supérieur à 0,15 R"
    base.update(over)
    return ConsideredOption.model_validate(base)


def test_only_hybrid_and_agent_decisions_are_recorded() -> None:
    with pytest.raises(ValidationError, match="hybride et agent"):
        decision(approach=Approach.DETERMINISTIC)
    assert decision(approach=Approach.HYBRID).approach is Approach.HYBRID


def test_acting_cites_intents_and_abstaining_emits_none() -> None:
    with pytest.raises(ValidationError, match="intentions"):
        decision(action="OPEN", options=(option(True),))
    with pytest.raises(ValidationError, match="intentions"):
        decision(intent_ids=(uuid4(),))
    with pytest.raises(ValidationError, match="option retenue"):
        decision(action="OPEN", intent_ids=(uuid4(),), options=(option(False),))
    with pytest.raises(ValidationError, match="abstention"):
        decision(options=(option(True),))
    opened = decision(action="OPEN", intent_ids=(uuid4(),), options=(option(True), option(False, option_id="mr-xau")))
    assert opened.action == "OPEN"


def test_rejected_options_say_why() -> None:
    with pytest.raises(ValidationError, match="pourquoi"):
        ConsideredOption(option_id="x-opt", chosen=False)
    with pytest.raises(ValidationError, match="version"):
        option(True, strategy_id="xau-orb")


def test_escalation_to_a_human_is_explicit() -> None:
    with pytest.raises(ValidationError, match="escalation_reason"):
        decision(action="ESCALATE")
    assert decision(action="ESCALATE", escalation_reason="refus répétés").action == "ESCALATE"
    with pytest.raises(ValidationError, match="escalation_reason"):
        decision(escalation_reason="sans objet")


def test_decision_records_model_cutoffs_for_contamination_audit() -> None:
    use = ModelUse(
        request_id=uuid4(),
        model_ref="fake/primary",
        model_knowledge_cutoff=date(2026, 6, 30),
        as_of=NOW - timedelta(days=200),
        temporal_guarantee="LOOKAHEAD_POSSIBLE",
    )
    d = decision(models=(use,), as_of=NOW - timedelta(days=200))
    assert d.exploration_only
    assert not decision().exploration_only
    with pytest.raises(ValidationError, match="model_knowledge_cutoff"):
        ModelUse(request_id=uuid4(), model_ref="fake/primary", temporal_guarantee="LIVE")  # type: ignore[call-arg]
    with pytest.raises(ValidationError, match="as_of"):
        decision(as_of=NOW + timedelta(seconds=1))


def outcome(**over: Any) -> DecisionOutcome:
    base: dict[str, Any] = dict(
        outcome_id=uuid4(),
        decision_id=uuid4(),
        recorded_at=NOW,
        kind="CONTROL_DECISION",
        intent_id=uuid4(),
        control_status="REFUSED",
        check_results=(CheckResult(rule_id="spread-max", passed=False, detail="spread 3,1 > 2,0"),),
        data_origin=DataOrigin.SIMULATED,
    )
    base.update(over)
    return DecisionOutcome.model_validate(base)


def test_refusal_outcome_cites_the_failed_rule() -> None:
    assert outcome().control_status == "REFUSED"
    with pytest.raises(ValidationError, match="règle non satisfaite"):
        outcome(check_results=(CheckResult(rule_id="spread-max", passed=True),))
    with pytest.raises(ValidationError, match="intention"):
        outcome(intent_id=None)
    with pytest.raises(ValidationError, match="contrôle"):
        outcome(kind="NOTE", note="x")
    result = outcome(
        kind="TRADE_RESULT",
        control_status=None,
        check_results=(),
        intent_id=None,
        trade_id=uuid4(),
        net_profit=Decimal("-1.20"),
    )
    assert result.net_profit == Decimal("-1.20")
    with pytest.raises(ValidationError, match="résultat de trade"):
        outcome(kind="TRADE_RESULT", control_status=None, check_results=(), intent_id=None)
