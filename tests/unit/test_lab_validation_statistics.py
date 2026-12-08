"""Statistiques de la validation (jalon 2.4, incrément 2), contre des références publiées ou exactes.

Références :

- loi de Student : formes fermées exactes pour 1 à 5 degrés de liberté (les impaires 3 et 5 évaluées en précision
  décimale de 50 chiffres, sans perte dans les queues), et valeurs critiques des tables usuelles (6 décimales) ;
- loi normale : queues calculées en précision de 80 chiffres (série de erf), concordantes avec Abramowitz et Stegun,
  table 26.1 ; quantiles usuels ;
- test apparié : données *sleep* de Student (Cushny et Peebles, 1905), résultat publié t = -4.0621, 9 ddl,
  p = 0.002833 (bilatéral) ;
- Benjamini et Hochberg (1995), exemple des 15 valeurs p : 4 rejets au seuil 0.05.

Les tolérances sont celles de la précision des références (6 décimales d'une table, 4 chiffres d'un résultat
publié), jamais élargies pour faire passer un calcul (plan 2.4, complément 6).
"""

from __future__ import annotations

import math
from decimal import Decimal, getcontext, localcontext

import pytest

from traderia.lab.validation.statistics import (
    BOOTSTRAP_RNG,
    StatisticsError,
    benjamini_hochberg,
    block_bootstrap_mean,
    correct,
    holm,
    mean_t_test,
    normal_cdf,
    normal_ppf,
    normal_sf,
    paired_diff_t_test,
    regularized_beta,
    student_t_cdf,
    student_t_sf,
    t_p_value,
)

PI_50 = Decimal("3.14159265358979323846264338327950288419716939937510582097494459")


def _atan_inverse(u: Decimal) -> Decimal:
    """``atan(1/u)`` pour ``u > 1`` par sa série, en précision décimale."""
    z = 1 / u
    total, power, k = Decimal(0), z, 0
    while True:
        term = power / (2 * k + 1)
        if term < Decimal(10) ** -(getcontext().prec + 2):
            return total
        total += -term if k % 2 else term
        power *= z * z
        k += 1


def exact_sf(t: float, df: int) -> float:
    """Queue exacte ``P(T > t)``, ``t > 0``, par les formes fermées de la loi de Student."""
    if df == 1:
        return math.atan(1 / t) / math.pi
    if df == 2:
        root = math.sqrt(2 + t * t)
        return 1 / (root * (root + t))
    if df == 4:
        s = t / math.sqrt(4 + t * t)
        one_minus_s = (4 / (4 + t * t)) / (1 + s)
        return 0.25 * one_minus_s * one_minus_s * (2 + s)
    with localcontext() as context:
        context.prec = 50
        u = Decimal(t) / Decimal(df).sqrt()
        w = 1 + u * u
        polynomial = 1 if df == 3 else 1 + Decimal(2) / (3 * w)
        return float((_atan_inverse(u) - u / w * polynomial) / PI_50)


# --- Loi de Student ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("df", [1, 2, 4])
@pytest.mark.parametrize("t", [0.1, 0.5, 1.0, 2.0, 3.5, 10.0, 50.0, 300.0, 2_000.0, 1e4, 1e5])
def test_student_tail_matches_the_closed_forms_for_even_and_unit_degrees(t: float, df: int) -> None:
    expected = exact_sf(t, df)
    assert student_t_sf(t, df) == pytest.approx(expected, rel=1e-12)
    assert student_t_sf(-t, df) == pytest.approx(1 - expected, rel=1e-12)


@pytest.mark.parametrize("df", [3, 5])
@pytest.mark.parametrize("t", [3.0, 4.5, 10.0, 50.0, 300.0, 2_000.0, 1e4])
def test_student_tail_matches_the_closed_forms_for_odd_degrees(t: float, df: int) -> None:
    assert student_t_sf(t, df) == pytest.approx(exact_sf(t, df), rel=1e-12)


@pytest.mark.parametrize(("t", "df"), [(1e5, 2), (1e4, 3), (2_000.0, 4), (1_000.0, 5), (1e7, 1)])
def test_far_tails_below_one_in_a_million_keep_full_relative_accuracy(t: float, df: int) -> None:
    expected = exact_sf(t, df)
    assert expected < 1e-6
    assert student_t_sf(t, df) == pytest.approx(expected, rel=1e-12)


@pytest.mark.parametrize(
    ("critical", "df", "tail"),
    [
        (12.706205, 1, 0.025),
        (4.302653, 2, 0.025),
        (3.182446, 3, 0.025),
        (2.776445, 4, 0.025),
        (2.570582, 5, 0.025),
        (2.228139, 10, 0.025),
        (2.042272, 30, 0.025),
        (22.327125, 2, 0.001),
        (10.214532, 3, 0.001),
        (5.893430, 5, 0.001),
        (8.610302, 4, 0.0005),
        (3.169273, 10, 0.005),
    ],
)
def test_student_tail_matches_published_critical_values(critical: float, df: int, tail: float) -> None:
    assert student_t_sf(critical, df) == pytest.approx(tail, abs=1e-7)


def test_student_distribution_edges() -> None:
    assert student_t_sf(0.0, 7) == 0.5
    assert student_t_sf(math.inf, 3) == 0.0
    assert student_t_sf(-math.inf, 3) == 1.0
    assert student_t_sf(1e200, 2) == pytest.approx(1 / (1e200 * 1e200), rel=1e-12)
    assert student_t_cdf(1.5, 6) == pytest.approx(1 - student_t_sf(1.5, 6), rel=1e-15)
    with pytest.raises(StatisticsError):
        student_t_sf(1.0, 0)
    with pytest.raises(StatisticsError):
        student_t_sf(math.nan, 3)
    with pytest.raises(StatisticsError):
        regularized_beta(1.0, 1.0, 0.3, 0.6)


def exact_sf_even(t: float, df: int) -> float:
    """Queue exacte pour ``df`` pair : ``I_x(n, 1/2) = 1 - sqrt(1 - x) sum_{k<n} (1/2)_k / k! x^k``, ``n = df / 2``,
    en précision décimale de 50 chiffres (aucune cancellation visible)."""
    with localcontext() as context:
        context.prec = 50
        square = Decimal(t) * Decimal(t)
        x = Decimal(df) / (df + square)
        s = Decimal(t) / (df + square).sqrt()
        total, term = Decimal(0), Decimal(1)
        for k in range(df // 2):
            total += term
            term *= (Decimal(k) + Decimal("0.5")) / (k + 1) * x
        return float((1 - s * total) / 2)


def test_the_even_reference_agrees_with_the_closed_forms() -> None:
    for t in (0.5, 3.0, 40.0):
        assert exact_sf_even(t, 2) == pytest.approx(exact_sf(t, 2), rel=1e-14)
        assert exact_sf_even(t, 4) == pytest.approx(exact_sf(t, 4), rel=1e-14)


@pytest.mark.parametrize("df", [30, 1_000, 100_000, 1_000_000])
@pytest.mark.parametrize("t", [1.0, 3.0, 5.0, 8.0])
def test_large_degrees_of_freedom_keep_full_relative_accuracy(t: float, df: int) -> None:
    """Grands degrés de liberté et queues lointaines : contrôle la bêta logarithmique stable (aucune cancellation de
    ``lgamma``) contre la référence exacte."""
    assert student_t_sf(t, df) == pytest.approx(exact_sf_even(t, df), rel=1e-12)


# --- Loi normale ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("z", "tail"),
    [
        (5.0, 2.8665157187919391e-07),
        (6.0, 9.8658764503769814e-10),
        (8.0, 6.2209605742717841e-16),
    ],
)
def test_normal_tail_is_exact_far_out(z: float, tail: float) -> None:
    assert normal_sf(z) == pytest.approx(tail, rel=1e-13)
    assert normal_cdf(-z) == pytest.approx(tail, rel=1e-13)


@pytest.mark.parametrize(
    ("p", "quantile"), [(0.975, 1.959963984540054), (0.995, 2.5758293035489004), (0.999, 3.090232306167813)]
)
def test_normal_quantiles_match_the_usual_values(p: float, quantile: float) -> None:
    assert normal_ppf(p) == pytest.approx(quantile, rel=1e-14)


@pytest.mark.parametrize("p", [1e-3, 1e-6, 1e-10, 1e-15, 1e-50, 1e-200])
def test_normal_quantile_and_tail_invert_each_other_in_the_far_tail(p: float) -> None:
    assert normal_cdf(normal_ppf(p)) == pytest.approx(p, rel=1e-12)


def test_normal_quantile_refuses_impossible_probabilities() -> None:
    for p in (0.0, 1.0, -0.1, 1.5):
        with pytest.raises(StatisticsError):
            normal_ppf(p)


# --- Tests de Student ----------------------------------------------------------------------------------------------

SLEEP_GROUP_1 = (0.7, -1.6, -0.2, -1.2, -0.1, 3.4, 3.7, 0.8, 0.0, 2.0)
SLEEP_GROUP_2 = (1.9, 0.8, 1.1, 0.1, -0.1, 4.4, 5.5, 1.6, 4.6, 3.4)


def test_paired_test_reproduces_the_published_sleep_example() -> None:
    outcome = paired_diff_t_test(SLEEP_GROUP_1, SLEEP_GROUP_2, alternative="TWO_SIDED")
    assert outcome.statistic == pytest.approx(-4.0621, abs=5e-5)
    assert outcome.df == 9
    assert outcome.p_value == pytest.approx(0.002833, abs=5e-7)
    assert outcome.estimate == pytest.approx(-1.58, abs=1e-12)
    assert outcome.statistic_name == "paired-diff-t-test"


def test_one_sided_p_values_follow_the_alternative() -> None:
    less = paired_diff_t_test(SLEEP_GROUP_1, SLEEP_GROUP_2, alternative="LESS")
    greater = paired_diff_t_test(SLEEP_GROUP_1, SLEEP_GROUP_2, alternative="GREATER")
    assert less.p_value == pytest.approx(0.002833 / 2, abs=5e-7)
    assert greater.p_value == pytest.approx(1 - less.p_value, rel=1e-14)
    assert t_p_value(-4.0621, 9, "TWO_SIDED") == pytest.approx(0.002833, abs=5e-7)


def test_the_mean_test_uses_the_declared_null_value() -> None:
    values = [0.4, -0.2, 1.1, 0.3, 0.9, -0.5, 0.6]
    shifted = mean_t_test([v - 0.25 for v in values], alternative="GREATER")
    direct = mean_t_test(values, null_value=0.25, alternative="GREATER")
    assert direct.statistic == pytest.approx(shifted.statistic, rel=1e-12)
    assert direct.p_value == pytest.approx(shifted.p_value, rel=1e-12)
    assert direct.statistic_name == "mean-r-t-test"


@pytest.mark.parametrize("values", [[1.0], [], [2.0, 2.0, 2.0], [1.0, math.inf], [1.0, math.nan, 2.0]])
def test_an_undefined_t_test_is_refused_never_given_a_p_value(values: list[float | None]) -> None:
    with pytest.raises(StatisticsError):
        mean_t_test(values, alternative="GREATER")


def test_paired_samples_of_different_lengths_are_refused() -> None:
    with pytest.raises(StatisticsError, match="longueurs"):
        paired_diff_t_test([1.0, 2.0], [1.0], alternative="TWO_SIDED")


# --- Bootstrap par blocs -------------------------------------------------------------------------------------------

RESULTS_R = [1.2, -1.0, 0.8, -1.0, 2.1, -1.0, 0.4, 1.5, -1.0, 0.9, -0.3, 1.8, -1.0, 0.6, 1.1, -1.0, 0.2, 2.4]


def test_the_bootstrap_is_reproducible_from_its_seed() -> None:
    first = block_bootstrap_mean(RESULTS_R, alternative="GREATER", block_length=3, resamples=999, seed=7)
    again = block_bootstrap_mean(RESULTS_R, alternative="GREATER", block_length=3, resamples=999, seed=7)
    other = block_bootstrap_mean(RESULTS_R, alternative="GREATER", block_length=3, resamples=999, seed=8)
    assert first == again
    assert first.p_value != other.p_value
    assert (first.seed, first.rng, first.block_length, first.resamples) == (7, BOOTSTRAP_RNG, 3, 999)


def test_the_bootstrap_p_value_is_never_zero_and_follows_the_alternative() -> None:
    strong = [0.9 + 0.01 * i for i in range(40)]
    greater = block_bootstrap_mean(strong, alternative="GREATER", block_length=4, resamples=499, seed=1)
    less = block_bootstrap_mean(strong, alternative="LESS", block_length=4, resamples=499, seed=1)
    assert greater.p_value == pytest.approx(1 / 500)
    assert less.p_value == pytest.approx(1.0)


def test_the_bootstrap_agrees_with_the_t_test_on_independent_data() -> None:
    t_test = mean_t_test(RESULTS_R, alternative="TWO_SIDED")
    bootstrap = block_bootstrap_mean(RESULTS_R, alternative="TWO_SIDED", block_length=1, resamples=4_999, seed=3)
    assert abs(bootstrap.p_value - t_test.p_value) < 0.1


@pytest.mark.parametrize(
    "changes", [{"block_length": 0}, {"block_length": 19}, {"resamples": 0}, {"seed": -1}, {"seed": 2**63}]
)
def test_malformed_bootstrap_parameters_are_refused(changes: dict[str, int]) -> None:
    parameters = {"block_length": 3, "resamples": 99, "seed": 1, **changes}
    with pytest.raises(StatisticsError):
        block_bootstrap_mean(RESULTS_R, alternative="GREATER", **parameters)


# --- Holm et Benjamini-Hochberg -----------------------------------------------------------------------------------

BH_1995 = (
    0.0001,
    0.0004,
    0.0019,
    0.0095,
    0.0201,
    0.0278,
    0.0298,
    0.0344,
    0.0459,
    0.3240,
    0.4262,
    0.5719,
    0.6528,
    0.7590,
    1.0000,
)


def test_benjamini_hochberg_reproduces_the_published_example() -> None:
    result = benjamini_hochberg(BH_1995, 0.05)
    assert result.rejected == (True,) * 4 + (False,) * 11


def test_holm_is_stricter_on_the_same_family() -> None:
    result = holm(BH_1995, 0.05)
    assert result.rejected == (True,) * 3 + (False,) * 12  # 0.0095 > 0.05 / 12
    bh = benjamini_hochberg(BH_1995, 0.05)
    assert all(h >= b for h, b in zip(result.adjusted, bh.adjusted, strict=True))


def test_adjusted_values_follow_the_definitions_with_ties() -> None:
    p_values = (0.04, 0.01, 0.04, 0.01)
    assert holm(p_values, 0.05).adjusted == pytest.approx((0.08, 0.04, 0.08, 0.04))
    assert benjamini_hochberg(p_values, 0.05).adjusted == pytest.approx((0.04, 0.02, 0.04, 0.02))
    assert holm((0.5, 0.6), 0.05).adjusted == pytest.approx((1.0, 1.0))  # plafonnées à 1, monotones


def test_adjustments_do_not_depend_on_the_order_of_the_family() -> None:
    p_values = [0.002, 0.03, 0.011, 0.2, 0.049, 0.011]
    order = [3, 0, 5, 1, 4, 2]
    shuffled = [p_values[i] for i in order]
    for adjust in (holm, benjamini_hochberg):
        direct = adjust(p_values, 0.05).adjusted
        assert adjust(shuffled, 0.05).adjusted == tuple(direct[i] for i in order)
        assert all(a >= p for a, p in zip(direct, p_values, strict=True))


def test_the_correction_is_the_one_the_purpose_imposes() -> None:
    assert correct(BH_1995, "HOLM", 0.05) == holm(BH_1995, 0.05)
    assert correct(BH_1995, "BENJAMINI_HOCHBERG", 0.05) == benjamini_hochberg(BH_1995, 0.05)
    with pytest.raises(StatisticsError, match="inconnue"):
        correct(BH_1995, "BONFERRONI", 0.05)  # type: ignore[arg-type]


@pytest.mark.parametrize(("p_values", "alpha"), [((), 0.05), ((0.1, 1.2), 0.05), ((0.1,), 0.0), ((0.1,), 1.0)])
def test_malformed_families_are_refused(p_values: tuple[float, ...], alpha: float) -> None:
    with pytest.raises(StatisticsError):
        holm(p_values, alpha)
    with pytest.raises(StatisticsError):
        benjamini_hochberg(p_values, alpha)


def test_the_bootstrap_refuses_missing_values() -> None:
    with pytest.raises(StatisticsError, match="manquante"):
        block_bootstrap_mean([1.0, None, 2.0], alternative="GREATER", block_length=1, resamples=9, seed=1)


def test_two_observations_are_the_minimum_for_a_t_test() -> None:
    outcome = mean_t_test([1.0, 3.0], alternative="GREATER")
    assert outcome.df == 1
    assert outcome.statistic == pytest.approx(2.0)  # moyenne 2, écart-type sqrt(2), erreur type 1
    assert outcome.p_value == pytest.approx(math.atan(1 / 2.0) / math.pi, rel=1e-12)  # Cauchy exacte
