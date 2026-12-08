"""Frontières entre les comptes A, B et C (jalon 1.6, incrément 3) : une intention dont le compte n'est cité par aucun
mandat en vigueur est refusée ; un registre virtuel par compte ; B et C sans mandat refusent toute intention."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW, intent, mandate
from tests.unit.test_document_registry import register
from tests.unit.test_risk_engine import context, engine
from tests.unit.test_risk_rules import ledger
from traderia.control.boundaries import mandate_for_account
from traderia.control.registry import mandate_registry
from traderia.control.risk import rules
from traderia.core.contracts import RiskDecision, RiskDecisionStatus

A, B, C = "xm-demo-a", "xm-demo-b", "xm-demo-c"


def _failed(decision: RiskDecision) -> set[str]:
    return {check.rule_id for check in decision.checks if not check.passed}


def test_the_mandate_citing_the_account_is_found() -> None:
    m1 = mandate()
    assert mandate_for_account([m1], A) == m1


@pytest.mark.parametrize("account", [B, C])
def test_an_account_without_a_mandate_has_none(account: str) -> None:
    assert mandate_for_account([mandate()], account) is None
    assert mandate_for_account([], account) is None


def test_two_mandates_citing_the_same_account_is_ambiguous_and_refused() -> None:
    first = mandate()
    second = mandate(mandate_id="m2-demo")
    with capture_logs() as logs:
        assert mandate_for_account([first, second], A) is None
    assert [log["event"] for log in logs] == ["mandate_for_account_ambiguous"]
    assert logs[0]["mandate_ids"] == ["m1-demo", "m2-demo"]


def test_the_registry_lists_only_the_mandates_in_force(tmp_path: Path) -> None:
    registry = mandate_registry(tmp_path / "mandates.jsonl")
    register(registry, mandate())
    register(registry, mandate(mandate_id="m-later", valid_from=NOW + timedelta(days=2)))
    assert [m.mandate_id for m in registry.in_force(NOW)] == ["m1-demo"]
    assert [m.mandate_id for m in registry.in_force(NOW + timedelta(days=3))] == ["m-later", "m1-demo"]
    assert registry.in_force(NOW + timedelta(days=400)) == []
    assert mandate_for_account(registry.in_force(NOW), B) is None


@pytest.mark.parametrize("account", [B, C])
def test_b_and_c_without_a_mandate_refuse_every_intent(account: str) -> None:
    resolved = mandate_for_account([mandate()], account)
    decision = engine().evaluate(
        intent(account_ref=account), context(mandate=resolved, ledger=ledger(account_ref=account))
    )
    assert decision.status is RiskDecisionStatus.REJECTED
    assert rules.RULE_MANDATE_IN_FORCE in _failed(decision)


@pytest.mark.parametrize("account", [B, C])
def test_a_mandate_of_a_does_not_cover_b_or_c(account: str) -> None:
    decision = engine().evaluate(intent(account_ref=account), context(ledger=ledger(account_ref=account)))
    assert decision.status is RiskDecisionStatus.REJECTED
    assert rules.RULE_ACCOUNT in _failed(decision)


@pytest.mark.parametrize("account", [B, C])
def test_the_virtual_ledger_of_a_never_sizes_another_account(account: str) -> None:
    shared = mandate(account_refs=(A, account))  # même mandat : le registre reste propre à chaque compte
    decision = engine().evaluate(intent(account_ref=account), context(mandate=shared, ledger=ledger(account_ref=A)))
    assert decision.status is RiskDecisionStatus.REJECTED
    assert "risk.ledger.consistency" in _failed(decision)
