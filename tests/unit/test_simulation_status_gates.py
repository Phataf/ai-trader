"""Le statut de simulation devant les vraies portes : Risk Engine, porte statistique (ADR 0009), journal des statuts."""

from __future__ import annotations

from decimal import Decimal
from typing import Any, cast
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import Engine

from tests.factories import NOW, intent
from tests.simulation_support import KEYS, SESSION, declared, session_mandate
from tests.unit.test_risk_engine import context, engine
from tests.unit.test_risk_rules import ledger
from traderia.control.risk import rules
from traderia.control.simulation import NO_ADMISSION
from traderia.core.contracts import CheckResult, DataOrigin, RiskLimits, StrategyStatusChange
from traderia.core.contracts.enums import ValidationStatus
from traderia.core.status_journal import JournalRow, verify_status_journal
from traderia.lab.registry.store import PgLabRegistry

pytestmark = pytest.mark.unit

OFFENSIVE = RiskLimits(risk_per_trade=Decimal("0.05"))


def judged(*, under: dict[str, Any] | None = None, over: dict[str, Any] | None = None, **facts: Any) -> CheckResult:
    """La règle de statut, telle que le vrai moteur la rend dans sa décision. ``over`` change l'intention après sa
    construction : son contrat refuserait déjà ces valeurs."""
    ours = intent(account_ref=SESSION, data_origin=DataOrigin.SIMULATED).model_copy(update=over or {})
    mandate = session_mandate(**(under or {}))
    found = context(
        mandate=mandate,
        ledger=ledger(account_ref=SESSION, mandate_id=mandate.mandate_id),
        strategy_status=declared(ours.source),
        **facts,
    )
    decision = engine().evaluate(ours, found)
    (result,) = [check for check in decision.checks if check.rule_id == rules.RULE_STATUS]
    return result


def test_the_engine_accepts_the_declared_strategy_and_writes_that_it_is_not_admitted() -> None:
    result = judged()
    assert (result.passed, result.detail) == (True, NO_ADMISSION)


def test_the_engine_hands_the_origin_and_the_account_of_the_intent_to_the_rule() -> None:
    """Sans eux, la règle ne verrait que la déclaration."""
    assert not judged(over={"data_origin": DataOrigin.EXTERNAL_HISTORICAL}).passed
    assert not judged(over={"account_ref": "sim-s02"}).passed


@pytest.mark.parametrize("certificate", [False, True])
def test_the_statistical_gate_never_opens_for_it(certificate: bool) -> None:
    """Même avec un certificat vérifié : le statut de simulation n'est pas ``OFFENSIVE_QUALIFIED``."""
    result = judged(under={"limits": OFFENSIVE}, certificate_verified=certificate)
    assert not result.passed
    assert "offensif" in result.detail


def change_to(target: object) -> StrategyStatusChange:
    """Un changement que le propriétaire peut signer ; seul le statut visé varie."""
    held = declared()
    return StrategyStatusChange.model_validate(
        {
            "change_id": uuid4(),
            "strategy_id": held.strategy_id,
            "version": held.version,
            "from_status": ValidationStatus.DRAFT,
            "to_status": target,
            "decided_at": NOW,
            "decided_by": "OWNER",
            "reason": "essai",
        }
    )


@pytest.mark.parametrize("target", [NO_ADMISSION, "SIMULATION", declared()], ids=["text", "name", "object"])
def test_the_status_journal_cannot_hold_it(target: object) -> None:
    assert change_to(ValidationStatus.RETIRED).to_status is ValidationStatus.RETIRED  # le reste est conforme
    with pytest.raises(ValidationError) as refused:
        change_to(target)
    assert [(error["loc"], error["type"]) for error in refused.value.errors()] == [(("to_status",), "enum")]


def test_a_malformed_row_gives_no_status_and_degrades_the_journal() -> None:
    """Ligne qui n'est pas un changement de statut. Le refus du statut lui-même est prouvé par l'essai précédent."""
    held = declared()
    row = JournalRow(
        seq=1,
        change_id=uuid4(),
        payload=f'{{"strategy_id": "{held.strategy_id}", "status": "{NO_ADMISSION}"}}',
        previous_change_id=None,
    )
    found = verify_status_journal(held.strategy_id, held.version, [row], held.config_sha256, KEYS)
    assert found.status is None and found.degraded
    assert [anomaly.reason for anomaly in found.anomalies] == ["changement illisible"]


def test_the_registry_never_reaches_its_base_with_it() -> None:
    class Closed:
        def __getattr__(self, name: str) -> object:
            raise AssertionError(f"la base ne devait pas être touchée : {name}")

    registry = PgLabRegistry(cast(Engine, Closed()))
    with pytest.raises(AttributeError, match="decided_by"):
        registry.propose_status(cast(StrategyStatusChange, declared()), None)
