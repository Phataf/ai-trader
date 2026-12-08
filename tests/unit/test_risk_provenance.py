"""Règle de provenance du Risk Engine (ADR 0034) : le prix, l'intention, le mode et le type de la base concordent ;
une donnée simulée ne passe jamais pour une donnée XM, ni l'inverse."""

from __future__ import annotations

import pytest

from traderia.control.risk import rules
from traderia.core.contracts import DataOrigin, TradingMode
from traderia.core.provenance import EnvironmentKind


@pytest.mark.parametrize(
    ("tick_origin", "intent_origin", "mode", "environment", "passed"),
    [
        (DataOrigin.SIMULATED, DataOrigin.SIMULATED, TradingMode.DEMO, EnvironmentKind.SIMULATION, True),
        (DataOrigin.XM_DEMO, DataOrigin.XM_DEMO, TradingMode.DEMO, EnvironmentKind.OPERATIONAL, True),
        (DataOrigin.SIMULATED, DataOrigin.SIMULATED, TradingMode.DEMO, EnvironmentKind.OPERATIONAL, False),
        (DataOrigin.XM_DEMO, DataOrigin.XM_DEMO, TradingMode.DEMO, EnvironmentKind.SIMULATION, False),
        (DataOrigin.XM_DEMO, DataOrigin.SIMULATED, TradingMode.DEMO, EnvironmentKind.OPERATIONAL, False),
        (DataOrigin.EXTERNAL_HISTORICAL, DataOrigin.SIMULATED, TradingMode.DEMO, EnvironmentKind.SIMULATION, False),
        (DataOrigin.XM_REAL, DataOrigin.XM_REAL, TradingMode.DEMO, EnvironmentKind.OPERATIONAL, False),
        (DataOrigin.XM_DEMO, DataOrigin.XM_DEMO, TradingMode.REAL, EnvironmentKind.OPERATIONAL, False),
    ],
)
def test_price_provenance_matches_intent_mode_and_environment(
    tick_origin: DataOrigin, intent_origin: DataOrigin, mode: TradingMode, environment: EnvironmentKind, passed: bool
) -> None:
    result = rules.check_provenance(
        tick_origin=tick_origin, intent_origin=intent_origin, mode=mode, environment=environment
    )
    assert result.rule_id == rules.RULE_PROVENANCE
    assert result.passed is passed
