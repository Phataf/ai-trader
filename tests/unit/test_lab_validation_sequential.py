"""Contrôle séquentiel et futilité (jalon 2.4, incrément 4).

Références : constantes d'O'Brien-Fleming publiées (Jennison et Turnbull, 2000, table 2.3 ; bilatéral, alpha = 0.05,
regards équidistants) : 1.977, 2.004, 2.024, 2.040 pour 2 à 5 regards ; frontières 3.471, 2.454, 2.004 pour 3
regards (3 décimales publiées : tolérance 5e-4).
"""

from __future__ import annotations

import math

import pytest

from traderia.lab.registry import parse_futility_rule
from traderia.lab.validation.sequential import (
    conditional_power,
    crossing_probabilities,
    look_sizes,
    obrien_fleming,
    run_sequential,
    stagewise_p_value,
)
from traderia.lab.validation.statistics import Alternative, StatisticsError, normal_ppf, normal_sf


def equal(k: int) -> list[float]:
    return [i / k for i in range(1, k + 1)]


@pytest.mark.parametrize(("looks", "constant"), [(2, 1.977), (3, 2.004), (4, 2.024), (5, 2.040)])
def test_obrien_fleming_constants_match_the_published_table(looks: int, constant: float) -> None:
    plan = obrien_fleming(equal(looks), 0.05, two_sided=True)
    assert plan.boundary == pytest.approx(constant, abs=5e-4)
    assert math.fsum(crossing_probabilities(plan.fractions, [plan.boundary] * looks, two_sided=True)) == (
        pytest.approx(0.05, abs=1e-9)
    )


def test_three_look_boundaries_match_the_published_values() -> None:
    plan = obrien_fleming(equal(3), 0.05, two_sided=True)
    assert plan.z_boundaries == pytest.approx((3.471, 2.454, 2.004), abs=5e-4)


def test_one_sided_plans_spend_exactly_alpha() -> None:
    for fractions in ([0.5, 1.0], [0.3, 0.6, 1.0], [0.25, 0.5, 0.75, 1.0]):
        plan = obrien_fleming(fractions, 0.025)
        assert math.fsum(crossing_probabilities(plan.fractions, [plan.boundary] * len(fractions), two_sided=False)) == (
            pytest.approx(0.025, abs=1e-9)
        )


def test_a_single_look_is_the_fixed_sample_test() -> None:
    assert obrien_fleming([1.0], 0.05).boundary == pytest.approx(normal_ppf(0.95), rel=1e-15)
    assert obrien_fleming([1.0], 0.05, two_sided=True).boundary == pytest.approx(normal_ppf(0.975), rel=1e-15)


@pytest.mark.parametrize(
    ("fractions", "alpha"),
    [([0.5], 0.05), ([0.5, 0.4, 1.0], 0.05), ([0.0, 1.0], 0.05), ([], 0.05), ([1.0], 0.0), ([1.0], 0.5)],
)
def test_malformed_plans_are_refused(fractions: list[float], alpha: float) -> None:
    with pytest.raises(StatisticsError):
        obrien_fleming(fractions, alpha)


def test_stagewise_p_values() -> None:
    single = obrien_fleming([1.0], 0.05)
    assert stagewise_p_value(single, 0, 2.1) == pytest.approx(normal_sf(2.1), rel=1e-14)
    plan = obrien_fleming(equal(4), 0.025)
    assert stagewise_p_value(plan, 3, plan.z_boundaries[3]) == pytest.approx(0.025, abs=1e-9)
    first = stagewise_p_value(plan, 0, plan.z_boundaries[0])
    assert first == pytest.approx(normal_sf(plan.z_boundaries[0]), rel=1e-12)
    finals = [stagewise_p_value(plan, 3, z) for z in (-1.0, 0.0, 1.0, 2.0, 3.0)]
    assert finals == sorted(finals, reverse=True)
    assert stagewise_p_value(plan, 1, 5.0) < stagewise_p_value(plan, 2, 5.0)  # plus tôt, plus extrême


def test_conditional_power_closed_form() -> None:
    assert conditional_power(z=0.0, fraction=0.5, drift=0.0, final_boundary=1.96) == pytest.approx(
        normal_sf(1.96 / math.sqrt(0.5)), rel=1e-14
    )
    strong = conditional_power(z=2.5, fraction=0.5, drift=3.0, final_boundary=2.0)
    weak = conditional_power(z=-0.5, fraction=0.5, drift=0.5, final_boundary=2.0)
    assert strong > 0.9
    assert weak < 0.1
    for fraction in (0.0, 1.0):
        with pytest.raises(StatisticsError):
            conditional_power(z=1.0, fraction=fraction, drift=1.0, final_boundary=2.0)


def test_look_sizes_in_observations() -> None:
    assert look_sizes([0.5, 0.75, 1.0], 150) == (75, 113, 150)
    with pytest.raises(StatisticsError, match="même nombre"):
        look_sizes([0.6, 0.7, 1.0], 3)
    with pytest.raises(StatisticsError):
        look_sizes([1.0], 1)


STRONG = [1.0 + 0.3 * ((i * 7) % 5 - 2) for i in range(200)]
NULL = [(-1.0) ** i * (1.0 + 0.1 * (i % 3)) for i in range(200)]
FUTILITY = parse_futility_rule("conditional-power < 0.10 at 50% min_sample effect 0.05")


def test_a_strong_effect_stops_for_efficacy_at_the_first_look() -> None:
    outcome = run_sequential(STRONG, min_sample=150, fractions=[0.5, 0.75, 1.0], alpha=0.025, alternative="GREATER")
    assert (outcome.reason, outcome.stopped_at, outcome.complete) == ("EFFICACY", 0, True)
    assert outcome.looks[0].n == 75
    assert outcome.p_value is not None and outcome.p_value < 0.025


def test_the_mirror_alternative_stops_on_the_mirror_data() -> None:
    mirrored = [-value for value in STRONG]
    outcome = run_sequential(mirrored, min_sample=150, fractions=[0.5, 1.0], alpha=0.025, alternative="LESS")
    assert outcome.reason == "EFFICACY"
    assert outcome.looks[0].z > 0  # orienté vers l'alternative


def test_no_effect_stops_for_futility_when_the_rule_says_so() -> None:
    outcome = run_sequential(
        NULL, min_sample=150, fractions=[0.5, 1.0], alpha=0.025, alternative="GREATER", futility=FUTILITY
    )
    assert (outcome.reason, outcome.stopped_at) == ("FUTILITY", 0)
    assert outcome.looks[0].conditional_power is not None and outcome.looks[0].conditional_power < 0.10
    assert outcome.p_value is None
    assert outcome.futility_grammar_version == "1"


def test_without_a_futility_rule_the_experiment_runs_to_its_final_look() -> None:
    outcome = run_sequential(
        NULL, min_sample=150, fractions=[0.5, 1.0], alpha=0.025, alternative="GREATER", futility=None
    )
    assert (outcome.reason, outcome.stopped_at, outcome.complete) == (None, 1, True)
    assert outcome.p_value is not None and outcome.p_value > 0.025
    none_rule = run_sequential(
        NULL,
        min_sample=150,
        fractions=[0.5, 1.0],
        alpha=0.025,
        alternative="GREATER",
        futility=parse_futility_rule("none"),
    )
    assert none_rule.reason is None and none_rule.futility_grammar_version == "1"


def test_too_few_observations_leave_the_experiment_incomplete() -> None:
    outcome = run_sequential(STRONG[:60], min_sample=150, fractions=[0.5, 1.0], alpha=0.025, alternative="GREATER")
    assert (outcome.complete, outcome.p_value, outcome.looks) == (False, None, ())


def test_two_sided_plans_use_both_tails() -> None:
    outcome = run_sequential(
        [-v for v in STRONG], min_sample=150, fractions=[0.5, 1.0], alpha=0.05, alternative="TWO_SIDED"
    )
    assert outcome.plan.two_sided and outcome.reason == "EFFICACY"


def test_extreme_statistics_stay_finite_on_both_tails() -> None:
    far = [10.0 + 0.001 * (i % 3) for i in range(80)]
    cases: list[tuple[list[float], Alternative]] = [
        (far, "GREATER"),
        ([-v for v in far], "LESS"),
        ([-v for v in far], "TWO_SIDED"),
    ]
    for values, alternative in cases:
        outcome = run_sequential(values, min_sample=80, fractions=[1.0], alpha=0.05, alternative=alternative)
        assert math.isfinite(outcome.looks[0].z) and outcome.reason == "EFFICACY"
        assert outcome.p_value is not None and outcome.p_value < 1e-300


def test_missing_values_are_refused() -> None:
    with pytest.raises(StatisticsError, match="manquante"):
        run_sequential([1.0, None, 2.0], min_sample=2, fractions=[1.0], alpha=0.05, alternative="GREATER")
