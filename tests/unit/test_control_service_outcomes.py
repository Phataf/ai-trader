"""Résultat d'un jugement : les deux décisions, ou « non jugé » avec un code fermé, jamais confondu avec un refus."""

from __future__ import annotations

import inspect
from enum import StrEnum
from typing import get_type_hints
from uuid import UUID, uuid4

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW
from tests.unit.test_compliance_rules import risk
from traderia.control.compliance import rules as compliance_rules
from traderia.control.risk import rules as risk_rules
from traderia.control_service import ports
from traderia.control_service.outcomes import Judged, JudgementLog, NotJudged, NotJudgedCode
from traderia.core.contracts import (
    CheckResult,
    ComplianceDecision,
    ComplianceStatus,
    RiskDecision,
    RiskDecisionStatus,
)
from traderia.cycles.deals import DealCode

pytestmark = pytest.mark.unit

A = "xm-demo-a"


def compliance(intent_id: UUID) -> ComplianceDecision:
    passed = (CheckResult(rule_id="compliance.test", passed=True),)
    return ComplianceDecision(
        decision_id=uuid4(), intent_id=intent_id, decided_at=NOW, status=ComplianceStatus.ALLOWED, checks=passed
    )


def judged() -> Judged:
    intent_id = uuid4()
    return Judged(account_ref=A, risk=risk(intent_id), compliance=compliance(intent_id))


def unjudged(code: NotJudgedCode = NotJudgedCode.READ_FAILED, cause: StrEnum | None = None) -> NotJudged:
    return NotJudged(account_ref=A, intent_id=uuid4(), code=code, cause=cause)


def test_not_judged_is_not_a_decision() -> None:
    result = unjudged()
    assert not isinstance(result, Judged | RiskDecision)
    for name in ("risk", "compliance", "status", "checks", "allowed"):
        assert not hasattr(result, name)


def test_the_codes_share_no_name_with_a_rule_or_a_status() -> None:
    codes = {c.value for c in NotJudgedCode}
    rule_ids = {v for m in (risk_rules, compliance_rules) for k, v in vars(m).items() if k.startswith("RULE_")}
    assert not codes & (rule_ids | {s.value for s in RiskDecisionStatus})
    assert all(c.name == c.value for c in NotJudgedCode)


def test_a_cause_is_a_closed_code_never_a_text() -> None:
    assert unjudged(NotJudgedCode.DEALS_REFUSED, DealCode.UNATTRIBUTED).cause is DealCode.UNATTRIBUTED
    with pytest.raises(TypeError):
        unjudged(cause="compte 12345678")  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        unjudged("READ_FAILED")  # type: ignore[arg-type]


def test_both_decisions_concern_the_same_intent() -> None:
    with pytest.raises(ValueError, match="même intention"):
        Judged(account_ref=A, risk=risk(uuid4()), compliance=compliance(uuid4()))


def test_refusals_and_failures_to_judge_are_counted_and_logged_apart() -> None:
    log = JudgementLog()
    with capture_logs() as logs:
        log.record(judged())
        log.record(unjudged(NotJudgedCode.DEALS_REFUSED, DealCode.FUTURE))
        log.record(unjudged(NotJudgedCode.DEALS_REFUSED, DealCode.FUTURE))
        log.record(unjudged())
    assert log.judged == 1
    assert log.not_judged == {
        (NotJudgedCode.DEALS_REFUSED, DealCode.FUTURE): 2,
        (NotJudgedCode.READ_FAILED, None): 1,
    }
    assert [e["event"] for e in logs] == ["entry_judged", "entry_not_judged", "entry_not_judged", "entry_not_judged"]
    assert logs[1]["log_level"] == "warning" and (logs[1]["code"], logs[1]["cause"]) == ("DEALS_REFUSED", "FUTURE")
    assert not {"risk_status", "compliance_status"} & set(logs[1])
    assert logs[0]["risk_status"] == "APPROVED" and "code" not in logs[0]


def test_the_counts_cannot_be_changed_from_outside() -> None:
    log = JudgementLog()
    with pytest.raises(TypeError):
        log.not_judged[(NotJudgedCode.READ_FAILED, None)] = 5  # type: ignore[index]


# --- ports : une lecture manquante ne ressemble jamais à « rien » ---------------------------------------------------


@pytest.mark.parametrize("facts", [ports.BrokerFacts, ports.ControlFacts])
def test_every_fact_may_be_missing_and_none_has_a_default(facts: type) -> None:
    for name, hint in get_type_hints(facts).items():
        assert type(None) in getattr(hint, "__args__", ()), name
    with pytest.raises(TypeError):
        facts()


def test_the_service_has_no_port_able_to_send_or_to_issue() -> None:
    methods = {
        name
        for port in (ports.BrokerFactsPort, ports.ControlFactsPort, ports.RegisterPort, ports.HorizonPort)
        for name in vars(port)
        if not name.startswith("_")
    }
    assert methods == {
        "broker_facts",
        "control_facts",
        "unsettled_entries",
        "exits_due",
        "register",
        "record",
        "registered_horizon",
    }


def test_unsettled_entries_are_asked_as_of_the_start_of_the_broker_reading() -> None:
    """Sans la date, une entrée aboutie pendant la lecture ne serait vue nulle part."""
    asked = inspect.signature(ports.ControlFactsPort.unsettled_entries).parameters["as_of"]
    assert asked.kind is inspect.Parameter.KEYWORD_ONLY and asked.default is inspect.Parameter.empty
