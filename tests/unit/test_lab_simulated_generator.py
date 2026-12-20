"""Générateur ``SIMULATED`` (``lab/data/simulated.py``) : paramètres du jeu du MVP (fiche v2 du chantier 3).

Condition C1 du chantier 2 : sans les nouveaux paramètres, aucune graine existante ne change. Les empreintes de
référence ci-dessous ont été prises sur ``main`` 730dad9, avant tout changement du générateur, sur des cas qui
reprennent ceux des tests existants."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from decimal import Decimal

import pytest

from traderia.lab.data.simulated import SimulationParameters, VolatilityRegime, generate_bars

CALM_TREND = (
    VolatilityRegime(label="calm", annual_volatility=0.06, mean_duration_bars=400),
    VolatilityRegime(label="trend", annual_volatility=0.12, annual_drift=0.8, mean_duration_bars=300),
)

REFERENCE_CASES = {
    "m1-two-regimes-over-a-weekend": (
        SimulationParameters(
            symbol="SIMXAU",
            timeframe="M1",
            start=datetime(2025, 1, 10, 20, 0, tzinfo=UTC),
            bars=300,
            initial_price=Decimal("2000"),
            digits=2,
            spread_points=25,
            regimes=(
                VolatilityRegime(label="calm", annual_volatility=0.08, mean_duration_bars=50),
                VolatilityRegime(label="storm", annual_volatility=0.6, mean_duration_bars=50),
            ),
        ),
        7,
        300,
        "64d23c4d077c97f1c2605dbc7b8dfdbb223865921fd1bcf878e729345d636117",
    ),
    "m15-calm-and-trend": (
        SimulationParameters(
            symbol="SIMFX",
            timeframe="M15",
            start=datetime(2025, 1, 6, tzinfo=UTC),
            bars=3000,
            initial_price=Decimal("1.10000"),
            digits=5,
            spread_points=12,
            regimes=CALM_TREND,
        ),
        7,
        3000,
        "e5e909d0edd0ba3a3dd1adc180ca15c0c022ed813866d8df7082612fe612afdb",
    ),
    "h1-one-regime-from-sunday-reopening": (
        SimulationParameters(
            symbol="SIMFX",
            timeframe="H1",
            start=datetime(2025, 1, 5, 21, tzinfo=UTC),
            bars=480,
            initial_price=Decimal("1.10000"),
            digits=5,
            spread_points=12,
            regimes=(VolatilityRegime(label="calm", annual_volatility=0.06, mean_duration_bars=400),),
        ),
        3,
        480,
        "e60dd1b33b230919cec79a5e6c52b2eacefe69f75da4ac0cc1c59415758145e8",
    ),
    "h1-without-weekend-closure": (
        SimulationParameters(
            symbol="SIMFX",
            timeframe="H1",
            start=datetime(2025, 1, 6, tzinfo=UTC),
            bars=400,
            initial_price=Decimal("1.10000"),
            digits=5,
            spread_points=12,
            regimes=CALM_TREND,
            weekend_closure=False,
        ),
        11,
        400,
        "0f20d0b09e0885917e5566927b8c8df9cf543552b0cf1a1b7c51a3700aa00de2",
    ),
}


@pytest.mark.parametrize("case", sorted(REFERENCE_CASES))
def test_existing_seeds_are_unchanged(case: str) -> None:
    """C1 : mêmes paramètres et même graine, mêmes barres qu'avant les paramètres du jeu du MVP, champ par champ."""
    params, seed, count, expected = REFERENCE_CASES[case]
    bars = generate_bars(params, seed=seed)
    assert len(bars) == count
    assert hashlib.sha256("\n".join(bar.model_dump_json() for bar in bars).encode()).hexdigest() == expected
