"""Statut de simulation : une stratégie exacte, déclarée pour une session, **sans aucune admission**.

Ce n'est pas une valeur de ``ValidationStatus`` et rien ne le convertit en statut du laboratoire. La règle
``risk.strategy.status`` l'accepte sous la portée de simulation seulement, et l'écrit dans sa décision. Un mandat
offensif est toujours refusé : la porte statistique ne lit jamais ce statut.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any

import pytest

from tests.factories import intent, mandate, strategy
from tests.simulation_support import SESSION, declared, scope, session_account, session_mandate
from traderia.control.risk import rules
from traderia.control.simulation import NO_ADMISSION, SimulationStatus
from traderia.core.contracts import CheckResult, DataOrigin, Mandate, RiskLimits, StrategyHorizon, StrategyRef
from traderia.core.contracts.enums import ValidationStatus
from traderia.core.status_journal import VerifiedStatus

pytestmark = pytest.mark.unit

SOURCE = strategy(declared_status=ValidationStatus.DRAFT)
OTHER_SHA = "0" * 64


def judged(
    *,
    status: Any = None,
    source: StrategyRef = SOURCE,
    under: Mandate | None = None,
    certificate: bool = False,
    **intent_facts: Any,
) -> CheckResult:
    facts: dict[str, Any] = {"intent_origin": DataOrigin.SIMULATED, "account_ref": SESSION}
    facts.update(intent_facts)
    return rules.check_strategy_status(
        status=status if status is not None else declared(SOURCE),
        source=source,
        mandate=under or session_mandate(),
        certificate_verified=certificate,
        **facts,
    )


def test_the_declared_strategy_passes_and_the_decision_says_it_is_not_admitted() -> None:
    result = judged()
    assert result.passed
    assert result.rule_id == rules.RULE_STATUS
    assert result.detail == NO_ADMISSION == "statut de simulation, aucune admission"


@pytest.mark.parametrize(
    "change",
    [
        {"strategy_id": "autre-strategie"},
        {"strategy_version": "1.0.1"},
        {"artifact_sha256": OTHER_SHA},
        {"config_sha256": OTHER_SHA},
        {"horizon": StrategyHorizon.SWING},
    ],
)
def test_another_strategy_than_the_declared_one_is_refused(change: dict[str, Any]) -> None:
    result = judged(source=SOURCE.model_copy(update=change))
    assert not result.passed
    assert "déclarée" in result.detail


@pytest.mark.parametrize("origin", [None, *(o for o in DataOrigin if o is not DataOrigin.SIMULATED)])
def test_an_intent_that_is_not_simulated_is_refused(origin: DataOrigin | None) -> None:
    assert not judged(intent_origin=origin).passed


@pytest.mark.parametrize("name", [None, "sim-s02", "xm-demo-a"])
def test_an_intent_of_another_account_is_refused(name: str | None) -> None:
    assert not judged(account_ref=name).passed


def test_a_mandate_of_another_account_is_refused() -> None:
    assert not judged(under=session_mandate("sim-s02")).passed
    assert not judged(under=mandate()).passed
    assert not judged(status=declared(SOURCE, scope=scope(account=session_account("sim-s02")))).passed


def test_a_caller_that_says_nothing_of_the_intent_is_refused() -> None:
    result = rules.check_strategy_status(
        status=declared(SOURCE), source=SOURCE, mandate=session_mandate(), certificate_verified=False
    )
    assert not result.passed


@pytest.mark.parametrize("certificate", [False, True])
def test_an_offensive_mandate_is_always_refused(certificate: bool) -> None:
    offensive = session_mandate(limits=RiskLimits(risk_per_trade=Decimal("0.05")))
    assert offensive.offensive
    result = judged(under=offensive, certificate=certificate)
    assert not result.passed
    assert "offensif" in result.detail


def test_the_status_is_no_laboratory_status() -> None:
    held = declared(SOURCE)
    assert not isinstance(held, VerifiedStatus | ValidationStatus)
    assert not hasattr(held, "status")
    assert NO_ADMISSION not in {member.value for member in ValidationStatus}
    assert set(rules.ENTRY_STATUSES) == {ValidationStatus.DEMO_ADMITTED, ValidationStatus.OFFENSIVE_QUALIFIED}


@pytest.mark.parametrize("wrong", [{"artifact_sha256": "court"}, {"version": "1"}, {"strategy_id": ""}])
def test_an_inexact_declaration_is_refused(wrong: dict[str, Any]) -> None:
    with pytest.raises(ValueError, match="déclaration"):
        declared(SOURCE, **wrong)


def test_the_engine_hands_the_intent_to_the_rule() -> None:
    """Le moteur donne la provenance et le compte de l'intention : la règle ne se contente pas de la déclaration."""
    ours = intent(account_ref=SESSION, source=SOURCE)
    assert isinstance(declared(SOURCE), SimulationStatus)
    assert judged(intent_origin=ours.data_origin, account_ref=ours.account_ref).passed
