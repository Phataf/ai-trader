"""Sharpe dégonflé et PBO (jalon 2.4, incrément 3).

Références : exemple numérique publié de Bailey et López de Prado (2014), *The Deflated Sharpe Ratio* (Sharpe annuel
2,5 sur 1 250 jours, 100 essais, variance annuelle des Sharpe 0,5, asymétrie -3, aplatissement 10 : SR0 = 0.1132,
DSR = 0.9004, publiés à 4 décimales) ; formule de Lo (2002) dans le cas gaussien ; cas construits pour la CSCV, dont
un exemple calculé à la main.
"""

from __future__ import annotations

import math
import random
from datetime import UTC, datetime, timedelta

import pytest

from traderia.lab.validation.overfitting import (
    FamilyTrials,
    SharpeEstimate,
    annual_sharpe,
    cscv_matrix,
    deflated_sharpe,
    expected_max_sharpe,
    family_deflated_sharpe,
    period_sharpe,
    period_variance,
    probabilistic_sharpe,
    probability_of_backtest_overfitting,
    sharpe_estimate,
    trial_sharpe_variance,
)
from traderia.lab.validation.statistics import StatisticsError

# --- Sharpe dégonflé ------------------------------------------------------------------------------------------------


def test_the_deflated_sharpe_reproduces_the_published_example() -> None:
    estimate = SharpeEstimate(sharpe=2.5 / math.sqrt(250), observations=1250, skewness=-3.0, kurtosis=10.0)
    result = deflated_sharpe(estimate, n_trials=100, trial_sharpe_variance=0.5 / 250)
    assert result.benchmark == pytest.approx(0.1132, abs=5e-5)
    assert result.probability == pytest.approx(0.9004, abs=5e-5)


def test_the_probabilistic_sharpe_reduces_to_the_gaussian_formula() -> None:
    estimate = SharpeEstimate(sharpe=0.12, observations=401, skewness=0.0, kurtosis=3.0)
    z = 0.12 * math.sqrt(400) / math.sqrt(1 + 0.12**2 / 2)
    assert probabilistic_sharpe(estimate) == pytest.approx(0.5 * math.erfc(-z / math.sqrt(2)), rel=1e-14)


def test_more_registered_trials_deflate_more() -> None:
    estimate = SharpeEstimate(sharpe=0.15, observations=500, skewness=-0.5, kurtosis=4.0)
    probabilities = [
        deflated_sharpe(estimate, n_trials=n, trial_sharpe_variance=0.003).probability for n in (1, 2, 10, 100, 1000)
    ]
    assert probabilities == sorted(probabilities, reverse=True)
    assert probabilities[0] == pytest.approx(probabilistic_sharpe(estimate))  # un seul essai : aucun dégonflage


def test_expected_maximum_of_null_sharpes() -> None:
    assert expected_max_sharpe(1, 0.01) == 0.0
    assert expected_max_sharpe(50, 0.0) == 0.0
    assert expected_max_sharpe(50, 0.04) == pytest.approx(2 * expected_max_sharpe(50, 0.01), rel=1e-14)
    values = [expected_max_sharpe(n, 0.01) for n in (2, 5, 20, 200)]
    assert values == sorted(values)
    for n, variance in ((0, 0.01), (5, -0.1), (5, math.inf)):
        with pytest.raises(StatisticsError):
            expected_max_sharpe(n, variance)


def test_sample_moments_of_the_sharpe_estimate() -> None:
    estimate = sharpe_estimate([-1.0, 1.0, -1.0, 1.0, 2.0, -2.0])
    assert estimate.sharpe == 0.0
    assert estimate.skewness == pytest.approx(0.0, abs=1e-15)
    assert estimate.kurtosis == pytest.approx((4 * 1 + 2 * 16) / 6 / (12 / 6) ** 2)
    skewed = sharpe_estimate([0.0, 0.0, 0.0, 0.0, 10.0])
    assert skewed.skewness > 1.0
    assert sharpe_estimate([1.0, 2.0, 3.0]).sharpe == pytest.approx(2.0)


@pytest.mark.parametrize("values", [[1.0, 2.0], [1.0, 1.0, 1.0], [1.0, math.nan, 2.0]])
def test_undefined_sharpe_estimates_are_refused(values: list[float]) -> None:
    with pytest.raises(StatisticsError):
        sharpe_estimate(values)


def test_trial_variance_needs_two_finite_sharpes() -> None:
    assert trial_sharpe_variance([0.1, 0.3]) == pytest.approx(0.02)
    for values in ([0.1], [0.1, math.inf]):
        with pytest.raises(StatisticsError):
            trial_sharpe_variance(values)


def test_an_estimator_without_positive_variance_is_refused() -> None:
    with pytest.raises(StatisticsError, match="indéfini"):
        probabilistic_sharpe(SharpeEstimate(sharpe=1.0, observations=100, skewness=3.0, kurtosis=1.0))


# --- PBO -----------------------------------------------------------------------------------------------------------


def test_pbo_hand_computed_example() -> None:
    matrix = [[1.0, 0.0, 2.0], [1.0, 0.0, 2.0], [0.0, 3.0, -1.0], [0.0, 3.0, -1.0]]
    result = probability_of_backtest_overfitting(matrix, blocks=2, metric="MEAN")
    assert result.selected == (2, 1)
    assert result.logits == pytest.approx((math.log(1 / 3), math.log(1 / 3)))
    assert result.probability == 1.0
    assert (result.partitions, result.rows_used, result.rows_dropped) == (2, 4, 0)


def test_a_configuration_good_only_where_it_was_chosen_is_always_overfit() -> None:
    noise = random.Random(11)  # noqa: S311 - données de test reproductibles
    blocks, rows_per_block = 4, 10
    matrix = [
        [(1.0 if t // rows_per_block == k else -1.0) + 0.01 * noise.gauss(0.0, 1.0) for k in range(blocks)]
        for t in range(blocks * rows_per_block)
    ]
    assert probability_of_backtest_overfitting(matrix, blocks=blocks, metric="MEAN").probability == 1.0


def test_a_genuinely_dominant_configuration_is_never_overfit() -> None:
    noise = random.Random(3)  # noqa: S311 - données de test reproductibles
    matrix = [[1.0 + noise.gauss(0, 0.2)] + [noise.gauss(0, 1.0) for _ in range(7)] for _ in range(80)]
    result = probability_of_backtest_overfitting(matrix, blocks=8)
    assert result.probability == 0.0
    assert set(result.selected) == {0}
    assert result.partitions == math.comb(8, 4)


def test_pure_noise_gives_a_pbo_near_one_half() -> None:
    noise = random.Random(5)  # noqa: S311 - données de test reproductibles
    matrix = [[noise.gauss(0, 1.0) for _ in range(10)] for _ in range(160)]
    assert 0.25 < probability_of_backtest_overfitting(matrix, blocks=8).probability < 0.75


def test_ties_count_against_the_selected_configuration() -> None:
    matrix = [[1.0, 1.0, 1.0]] * 4
    result = probability_of_backtest_overfitting(matrix, blocks=2, metric="MEAN")
    assert set(result.selected) == {0}  # ex aequo en échantillon : la première
    assert result.probability == 1.0  # ex aequo hors échantillon : jamais réputée meilleure


def test_surplus_rows_are_dropped_from_the_oldest_and_counted() -> None:
    matrix = [[float(t), float(-t)] for t in range(10)]
    result = probability_of_backtest_overfitting(matrix, blocks=4, metric="MEAN")
    assert (result.rows_used, result.rows_dropped) == (8, 2)


@pytest.mark.parametrize(
    ("matrix", "blocks", "metric"),
    [
        ([[1.0, 2.0]] * 8, 3, "MEAN"),
        ([[1.0, 2.0]] * 8, 0, "MEAN"),
        ([[1.0, 2.0]] * 40, 18, "MEAN"),
        ([[1.0]] * 8, 2, "MEAN"),
        ([[1.0, 2.0], [1.0]], 2, "MEAN"),
        ([[1.0, math.nan]] * 4, 2, "MEAN"),
        ([[1.0, 2.0]] * 2, 2, "SHARPE"),
        ([], 2, "MEAN"),
        ([[1.0, 2.0]] * 4, 2, "MEDIAN"),
    ],
)
def test_malformed_cscv_inputs_are_refused(matrix: list[list[float]], blocks: int, metric: str) -> None:
    with pytest.raises(StatisticsError):
        probability_of_backtest_overfitting(matrix, blocks=blocks, metric=metric)  # type: ignore[arg-type]


# --- Conventions, essais de la famille, univers comparable (compléments du propriétaire, 2026-12-08) -------------


def test_annualisation_is_a_declared_conversion_only() -> None:
    assert period_sharpe(2.5, 250) == pytest.approx(2.5 / math.sqrt(250), rel=1e-15)
    assert annual_sharpe(period_sharpe(1.3, 52), 52) == pytest.approx(1.3, rel=1e-15)
    assert period_variance(0.5, 250) == pytest.approx(0.002, rel=1e-15)
    for periods in (0.0, -12.0, math.inf, math.nan):
        with pytest.raises(StatisticsError, match="périodes par an"):
            period_sharpe(1.0, periods)


def test_the_published_example_is_a_per_period_computation() -> None:
    """Le même Sharpe annuel donne un DSR différent selon la fréquence : la fréquence n'est jamais devinée."""
    daily = SharpeEstimate(sharpe=period_sharpe(2.5, 250), observations=1250, skewness=-3.0, kurtosis=10.0)
    weekly = SharpeEstimate(sharpe=period_sharpe(2.5, 52), observations=260, skewness=-3.0, kurtosis=10.0)
    first = deflated_sharpe(daily, n_trials=100, trial_sharpe_variance=period_variance(0.5, 250)).probability
    second = deflated_sharpe(weekly, n_trials=100, trial_sharpe_variance=period_variance(0.5, 52)).probability
    assert first == pytest.approx(0.9004, abs=5e-5)
    assert abs(first - second) > 1e-3


def test_small_samples_at_the_minimum_size() -> None:
    estimate = sharpe_estimate([0.5, -1.0, 2.0])
    assert estimate.observations == 3
    assert 0.0 < probabilistic_sharpe(estimate) < 1.0
    with pytest.raises(StatisticsError, match="au moins 3"):
        sharpe_estimate([0.5, -1.0])


def test_missing_values_are_refused_never_dropped() -> None:
    with pytest.raises(StatisticsError, match="manquante"):
        sharpe_estimate([0.5, None, 2.0, 1.0])


def test_the_deflation_counts_every_registered_trial_and_says_how() -> None:
    estimate = SharpeEstimate(sharpe=0.2, observations=300, skewness=0.0, kurtosis=3.0)
    executed = (0.2, 0.05, -0.1, 0.0)
    few = family_deflated_sharpe(estimate, FamilyTrials("f", registered=4, sharpes=executed))
    many = family_deflated_sharpe(estimate, FamilyTrials("f", registered=40, sharpes=executed))  # 36 abandons
    assert many.probability < few.probability
    assert (many.n_trials, many.trial_count_method, many.dependence_treatment) == (
        40,
        "ALL_REGISTERED_TRIALS",
        "NO_REDUCTION_CONSERVATIVE",
    )


def test_dependent_trials_are_not_discounted() -> None:
    """Dix essais quasi identiques (fortement dépendants) comptent pour dix : prudent, jamais pour un."""
    estimate = SharpeEstimate(sharpe=0.2, observations=300, skewness=0.0, kurtosis=3.0)
    clones = tuple(0.2 - 0.001 * k for k in range(10))
    result = family_deflated_sharpe(estimate, FamilyTrials("f", registered=10, sharpes=clones))
    assert result.n_trials == 10
    assert result.benchmark == pytest.approx(expected_max_sharpe(10, trial_sharpe_variance(clones)))


def test_a_trial_outside_its_family_or_an_unknown_variance_is_refused() -> None:
    estimate = SharpeEstimate(sharpe=0.3, observations=300, skewness=0.0, kurtosis=3.0)
    with pytest.raises(StatisticsError, match="ne figure pas"):
        family_deflated_sharpe(estimate, FamilyTrials("f", registered=3, sharpes=(0.1, 0.2)))
    with pytest.raises(StatisticsError, match="inconnue"):
        family_deflated_sharpe(estimate, FamilyTrials("f", registered=5, sharpes=(0.3,)))
    single = family_deflated_sharpe(estimate, FamilyTrials("f", registered=1, sharpes=(0.3,)))
    assert single.probability == pytest.approx(probabilistic_sharpe(estimate))
    for registered, sharpes in ((0, ()), (1, (0.1, 0.2)), (2, (math.nan,))):
        with pytest.raises(StatisticsError):
            FamilyTrials("f", registered=registered, sharpes=sharpes)


PERIODS = tuple(datetime(2025, 1, 6, tzinfo=UTC) + timedelta(weeks=k) for k in range(8))


def test_the_cscv_matrix_requires_the_same_periods_for_every_configuration() -> None:
    series = {"b": dict.fromkeys(PERIODS, 1.0), "a": {p: float(k) for k, p in enumerate(PERIODS)}}
    matrix = cscv_matrix(series)
    assert matrix.configurations == ("a", "b")
    assert matrix.periods == PERIODS
    assert matrix.rows[3] == (3.0, 1.0)
    missing_period = {"a": series["a"], "b": {p: 1.0 for p in PERIODS[1:]}}
    with pytest.raises(StatisticsError, match="non comparable"):
        cscv_matrix(missing_period)
    with pytest.raises(StatisticsError, match="manquante"):
        cscv_matrix({"a": series["a"], "b": {**series["b"], PERIODS[2]: None}})
    with pytest.raises(StatisticsError, match="deux configurations"):
        cscv_matrix({"a": series["a"]})


def test_degenerate_sharpe_columns_are_ranked_without_failing() -> None:
    """Colonne constante : Sharpe infini de son signe, ou nul ; documenté, jamais une division par zéro."""
    matrix = [[1.0, 0.0, -1.0 + 0.1 * (t % 2)] for t in range(8)]
    result = probability_of_backtest_overfitting(matrix, blocks=4)
    assert set(result.selected) == {0}
    assert result.probability == 0.0
