"""Statistiques du test principal et corrections de comparaisons multiples (jalon 2.4, incrément 2).

Bibliothèque standard seule (décision du propriétaire du 2026-12-07), vérifiée contre des références publiées :

- **loi normale** : queue par ``math.erfc`` (aucune soustraction ``1 - cdf`` qui perdrait la queue) ; quantile par
  ``statistics.NormalDist.inv_cdf`` (algorithme AS 241 de Wichura) ;
- **loi de Student** : fonction bêta incomplète régularisée en fraction continue de Lentz, la queue calculée
  directement (``1 - x`` passé exactement, jamais recalculé) ; vérifiée contre les formes fermées exactes pour 1 à 5
  degrés de liberté jusqu'à des probabilités de 1e-12 et contre les tables de valeurs critiques ;
- **tests** : ``mean-r-t-test`` (moyenne des résultats en R), ``paired-diff-t-test`` (différences appariées, contrôlé
  contre l'exemple publié des données *sleep* de Student), ``block-bootstrap-mean`` (bootstrap par blocs circulaires,
  graine fixe, générateur ``random.Random`` de Python, Mersenne Twister) ;
- **corrections** : Holm (confirmation, qualification) et Benjamini-Hochberg (exploration), valeurs ajustées
  monotones, ex aequo traités à l'identique ; contrôlées contre l'exemple publié de Benjamini et Hochberg (1995).

Une imprécision constatée ne s'absorbe jamais en élargissant une tolérance : elle va au propriétaire comme argument
pour une PR de dépendance ``scipy`` (plan 2.4, complément 6).
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass
from statistics import NormalDist
from typing import Final, Literal

from .errors import ValidationRuleError

Alternative = Literal["GREATER", "LESS", "TWO_SIDED"]
Correction = Literal["HOLM", "BENJAMINI_HOCHBERG"]

STATISTICS: Final = ("mean-r-t-test", "paired-diff-t-test", "block-bootstrap-mean")
"""Statistiques reconnues du test principal (``PrimaryTest.statistic``) ; toute autre est refusée."""
BOOTSTRAP_RNG: Final = "python-random-mt19937"
"""Générateur du bootstrap, consigné avec le résultat pour le rejeu."""

_EPS: Final = 1e-16
_TINY: Final = 1e-300
_MAX_ITERATIONS: Final = 20_000
_HUGE: Final = 1e150
_STANDARD_NORMAL: Final = NormalDist()


class StatisticsError(ValidationRuleError):
    """Calcul statistique impossible ou indéfini (échantillon trop petit, variance nulle, non-convergence)."""


# --- Lois -----------------------------------------------------------------------------------------------------------


def normal_sf(z: float) -> float:
    """``P(Z > z)`` pour la loi normale centrée réduite, exacte dans la queue."""
    return 0.5 * math.erfc(z / math.sqrt(2.0))


def normal_cdf(z: float) -> float:
    return 0.5 * math.erfc(-z / math.sqrt(2.0))


def normal_ppf(p: float) -> float:
    """Quantile de la loi normale centrée réduite, ``0 < p < 1``."""
    if not 0.0 < p < 1.0:
        raise StatisticsError("quantile normal : 0 < p < 1")
    return _STANDARD_NORMAL.inv_cdf(p)


def _beta_continued_fraction(a: float, b: float, x: float) -> float:
    """Fraction continue de la bêta incomplète (algorithme de Lentz modifié)."""
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) >= _TINY else _TINY)
    h = d
    for m in range(1, _MAX_ITERATIONS + 1):
        m2 = 2 * m
        for numerator in (
            m * (b - m) * x / ((qam + m2) * (a + m2)),
            -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2)),
        ):
            d = 1.0 + numerator * d
            d = 1.0 / (d if abs(d) >= _TINY else _TINY)
            c = 1.0 + numerator / c
            c = c if abs(c) >= _TINY else _TINY
            step = d * c
            h *= step
        if abs(step - 1.0) < _EPS:
            return h
    raise StatisticsError("bêta incomplète : la fraction continue ne converge pas")


_HALF_LOG_TWO_PI: Final = 0.5 * math.log(2.0 * math.pi)
_STIRLING: Final = (
    1.0 / 12.0,
    -1.0 / 360.0,
    1.0 / 1260.0,
    -1.0 / 1680.0,
    1.0 / 1188.0,
    -691.0 / 360360.0,
    1.0 / 156.0,
)


def _stirling_remainder(a: float) -> float:
    """``lgamma(a) - ((a - 1/2) ln a - a + ln(2 pi) / 2)``, par sa série asymptotique pour ``a >= 10``."""
    if a < 10.0:
        return math.lgamma(a) - ((a - 0.5) * math.log(a) - a + _HALF_LOG_TWO_PI)
    inverse_square = 1.0 / (a * a)
    total, power = 0.0, 1.0 / a
    for coefficient in _STIRLING:
        total += coefficient * power
        power *= inverse_square
    return total


def log_beta(a: float, b: float) -> float:
    """``ln B(a, b)`` sans la cancellation de ``lgamma`` aux grands arguments (méthode de TOMS 708) : le grand
    argument passe par le reste de Stirling et ``log1p``."""
    small, big = min(a, b), max(a, b)
    if big < 10.0:
        return math.lgamma(a) + math.lgamma(b) - math.lgamma(a + b)
    tail = (
        _stirling_remainder(big)
        - _stirling_remainder(big + small)
        - (big - 0.5) * math.log1p(small / big)
        - small * math.log(big + small)
        + small
    )
    if small < 10.0:
        return math.lgamma(small) + tail
    return _HALF_LOG_TWO_PI + (small - 0.5) * math.log(small) - small + _stirling_remainder(small) + tail


def _regularized_beta(a: float, b: float, x: float, y: float, *, log_x: float, log_y: float) -> float:
    if x == 0.0:
        return 0.0
    if y == 0.0:
        return 1.0
    log_front = a * log_x + b * log_y - log_beta(a, b)
    if x < (a + 1.0) / (a + b + 2.0):
        return math.exp(log_front) * _beta_continued_fraction(a, b, x) / a
    return 1.0 - math.exp(log_front) * _beta_continued_fraction(b, a, y) / b


def regularized_beta(a: float, b: float, x: float, y: float) -> float:
    """``I_x(a, b)`` avec ``y = 1 - x`` fourni exactement par l'appelant (aucune perte dans les queues)."""
    if a <= 0 or b <= 0 or not (0.0 <= x <= 1.0) or not (0.0 <= y <= 1.0) or abs(x + y - 1.0) > 1e-12:
        raise StatisticsError("bêta incomplète : a, b > 0 et x + y = 1, dans [0, 1]")
    log_x = math.log(x) if x > 0.0 else -math.inf
    log_y = math.log(y) if y > 0.0 else -math.inf
    return _regularized_beta(a, b, x, y, log_x=log_x, log_y=log_y)


def student_t_sf(t: float, df: float) -> float:
    """``P(T > t)`` pour la loi de Student à ``df`` degrés de liberté, la queue calculée directement.

    Avec ``q = t^2 / df`` : ``x = 1 / (1 + q)``, ``1 - x = q / (1 + q)``, leurs logarithmes par ``log1p`` (aucune
    perte quand ``df`` est grand ou ``t`` loin dans la queue)."""
    if not (df > 0 and math.isfinite(df)) or math.isnan(t):
        raise StatisticsError("loi de Student : df > 0 fini et t défini")
    if t == 0.0:
        return 0.5
    magnitude = abs(t)
    if math.isinf(magnitude):
        tail = 0.0
    else:
        log_q = 2.0 * math.log(magnitude) - math.log(df)
        if log_q > 700.0:
            inverse = math.exp(-log_q)
            x, y = inverse, 1.0
            log_y = -math.log1p(inverse)
            log_x = -log_q + log_y
        else:
            q = math.exp(log_q) if log_q > 0.0 else (magnitude / math.sqrt(df)) ** 2
            x, y = 1.0 / (1.0 + q), q / (1.0 + q)
            log_x = -math.log1p(q)
            log_y = math.log(q) + log_x
        tail = 0.5 * _regularized_beta(df / 2.0, 0.5, x, y, log_x=log_x, log_y=log_y)
    return tail if t > 0 else 1.0 - tail


def student_t_cdf(t: float, df: float) -> float:
    return student_t_sf(-t, df)


def t_p_value(statistic: float, df: float, alternative: Alternative) -> float:
    if alternative == "GREATER":
        return student_t_sf(statistic, df)
    if alternative == "LESS":
        return student_t_sf(-statistic, df)
    if alternative == "TWO_SIDED":
        return min(1.0, 2.0 * student_t_sf(abs(statistic), df))
    raise StatisticsError(f"alternative inconnue : {alternative}")


# --- Tests ---------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class TestOutcome:
    """Résultat d'un test : statistique, valeur p et ce qui permet de le rejouer."""

    __test__ = False  # pas une classe de test pytest

    statistic_name: str
    statistic: float
    p_value: float
    n: int
    estimate: float
    null_value: float
    alternative: Alternative
    df: float | None = None
    standard_error: float | None = None
    block_length: int | None = None
    resamples: int | None = None
    seed: int | None = None
    rng: str | None = None


def finite_sample(values: Sequence[float | None], minimum: int) -> tuple[float, ...]:
    """Échantillon complet et fini : une valeur manquante (``None``) ou non finie est refusée, jamais ignorée ni
    remplacée (aucune imputation silencieuse)."""
    sample: list[float] = []
    for value in values:
        if value is None:
            raise StatisticsError("valeur manquante : l'échantillon doit être complet")
        number = float(value)
        if not math.isfinite(number):
            raise StatisticsError("observation non finie")
        sample.append(number)
    if len(sample) < minimum:
        raise StatisticsError(f"au moins {minimum} observations")
    return tuple(sample)


def _check_alternative(alternative: Alternative) -> None:
    if alternative not in ("GREATER", "LESS", "TWO_SIDED"):
        raise StatisticsError(f"alternative inconnue : {alternative}")


def mean_t_test(
    values: Sequence[float | None],
    *,
    null_value: float = 0.0,
    alternative: Alternative,
    statistic_name: str = "mean-r-t-test",
) -> TestOutcome:
    """Test de Student sur la moyenne ; refuse une variance nulle (test indéfini, jamais une valeur p inventée)."""
    _check_alternative(alternative)
    sample = finite_sample(values, 2)
    n = len(sample)
    mean = math.fsum(sample) / n
    variance = math.fsum((value - mean) ** 2 for value in sample) / (n - 1)
    if variance == 0.0:
        raise StatisticsError("variance nulle : le test de Student est indéfini")
    standard_error = math.sqrt(variance / n)
    statistic = (mean - null_value) / standard_error
    return TestOutcome(
        statistic_name=statistic_name,
        statistic=statistic,
        p_value=t_p_value(statistic, n - 1, alternative),
        n=n,
        estimate=mean,
        null_value=null_value,
        alternative=alternative,
        df=float(n - 1),
        standard_error=standard_error,
    )


def paired_diff_t_test(
    first: Sequence[float], second: Sequence[float], *, null_value: float = 0.0, alternative: Alternative
) -> TestOutcome:
    """Test de Student sur les différences appariées ``first - second``."""
    if len(first) != len(second):
        raise StatisticsError("échantillons appariés de longueurs différentes")
    differences = [float(a) - float(b) for a, b in zip(first, second, strict=True)]
    return mean_t_test(differences, null_value=null_value, alternative=alternative, statistic_name="paired-diff-t-test")


def block_bootstrap_mean(
    values: Sequence[float | None],
    *,
    null_value: float = 0.0,
    alternative: Alternative,
    block_length: int,
    resamples: int,
    seed: int,
) -> TestOutcome:
    """Bootstrap par blocs circulaires de la moyenne (dépendance sérielle conservée dans les blocs).

    Valeur p sous l'hypothèse nulle par recentrage : la distribution de ``m* - m`` remplace celle de ``m - null`` ;
    ``p = (1 + #extrêmes) / (resamples + 1)``, jamais nulle. Longueur des blocs, nombre de tirages et graine sont
    préenregistrés (``config/lab/validation.yaml``)."""
    _check_alternative(alternative)
    sample = finite_sample(values, 2)
    n = len(sample)
    if not 1 <= block_length <= n:
        raise StatisticsError("longueur de bloc entre 1 et la taille de l'échantillon")
    if resamples < 1:
        raise StatisticsError("au moins un tirage de bootstrap")
    if not 0 <= seed < 2**63:
        raise StatisticsError("graine entre 0 et 2**63 - 1")
    mean = math.fsum(sample) / n
    observed = mean - null_value
    generator = random.Random(seed)  # noqa: S311 - rééchantillonnage reproductible, pas de la cryptographie
    blocks = -(-n // block_length)
    extreme = 0
    for _ in range(resamples):
        drawn: list[float] = []
        for _ in range(blocks):
            first = generator.randrange(n)
            drawn.extend(sample[(first + offset) % n] for offset in range(block_length))
        centered = math.fsum(drawn[:n]) / n - mean
        if alternative == "GREATER":
            extreme += centered >= observed
        elif alternative == "LESS":
            extreme += centered <= observed
        else:
            extreme += abs(centered) >= abs(observed)
    return TestOutcome(
        statistic_name="block-bootstrap-mean",
        statistic=observed,
        p_value=(1 + extreme) / (resamples + 1),
        n=n,
        estimate=mean,
        null_value=null_value,
        alternative=alternative,
        block_length=block_length,
        resamples=resamples,
        seed=seed,
        rng=BOOTSTRAP_RNG,
    )


# --- Comparaisons multiples ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Adjusted:
    """Valeurs p ajustées dans l'ordre d'entrée, et rejets au seuil ``alpha``."""

    correction: Correction
    alpha: float
    adjusted: tuple[float, ...]
    rejected: tuple[bool, ...]


def _check_family(p_values: Sequence[float], alpha: float) -> tuple[float, ...]:
    values = tuple(float(p) for p in p_values)
    if not values:
        raise StatisticsError("famille vide")
    if not all(0.0 <= p <= 1.0 for p in values):
        raise StatisticsError("valeur p hors de [0, 1]")
    if not 0.0 < alpha < 1.0:
        raise StatisticsError("alpha dans ]0, 1[")
    return values


def holm(p_values: Sequence[float], alpha: float) -> Adjusted:
    """Holm (1979), pas à pas descendant : ``p~(i) = max_{j <= i} min(1, (m - j + 1) p(j))``."""
    values = _check_family(p_values, alpha)
    m = len(values)
    order = sorted(range(m), key=lambda index: values[index])
    adjusted = [0.0] * m
    running = 0.0
    for rank, index in enumerate(order):
        running = max(running, min(1.0, (m - rank) * values[index]))
        adjusted[index] = running
    return Adjusted("HOLM", alpha, tuple(adjusted), tuple(p <= alpha for p in adjusted))


def benjamini_hochberg(p_values: Sequence[float], alpha: float) -> Adjusted:
    """Benjamini et Hochberg (1995), pas à pas ascendant : ``p~(i) = min_{j >= i} min(1, m p(j) / j)``."""
    values = _check_family(p_values, alpha)
    m = len(values)
    order = sorted(range(m), key=lambda index: values[index])
    adjusted = [0.0] * m
    running = 1.0
    for rank in range(m - 1, -1, -1):
        index = order[rank]
        running = min(running, 1.0, m * values[index] / (rank + 1))
        adjusted[index] = running
    return Adjusted("BENJAMINI_HOCHBERG", alpha, tuple(adjusted), tuple(p <= alpha for p in adjusted))


def correct(p_values: Sequence[float], correction: Correction, alpha: float) -> Adjusted:
    """Correction imposée par le but de l'expérience (``PrimaryTest.correction``)."""
    if correction == "HOLM":
        return holm(p_values, alpha)
    if correction == "BENJAMINI_HOCHBERG":
        return benjamini_hochberg(p_values, alpha)
    raise StatisticsError(f"correction inconnue : {correction}")
