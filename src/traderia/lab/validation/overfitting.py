"""Sharpe dégonflé et probabilité de surapprentissage (jalon 2.4, incrément 3).

- **Sharpe probabiliste** (Bailey et López de Prado, 2012) : ``PSR(SR*) = Phi((SR - SR*) sqrt(T - 1) /
  sqrt(1 - g3 SR + (g4 - 1) / 4 SR^2))``, ``g3`` l'asymétrie, ``g4`` l'aplatissement (non centré sur 3), Sharpe par
  période (jamais annualisé ici).
- **Sharpe dégonflé** (Bailey et López de Prado, 2014) : ``SR*`` est l'espérance du maximum de ``N`` Sharpe nuls,
  ``sqrt(V) ((1 - gamma) Phi^-1(1 - 1/N) + gamma Phi^-1(1 - 1/(N e)))``. ``N`` compte **tous** les essais enregistrés
  de la famille, abandonnés, échoués et futiles compris (plan 2.4, complément 3) : il se lit dans le registre, jamais
  dans la mémoire de l'agent. Vérifié contre l'exemple publié (DSR = 0.9004).
- **PBO par CSCV** (Bailey, Borwein, López de Prado et Zhu, 2017) : la matrice ``T x N`` (périodes x configurations)
  est coupée en ``S`` blocs contigus ; pour chaque choix de ``S/2`` blocs en échantillon, la meilleure configuration
  en échantillon est classée hors échantillon ; ``PBO`` est la part des partitions où elle finit dans la moitié
  basse (logit ``<= 0``).

Conventions : tout Sharpe est **par période** de l'échantillon (par trade pour une série de trades en R, par jour
pour une série quotidienne) ; l'annualisation n'est qu'une conversion d'affichage (``period_sharpe``,
``annual_sharpe``), déclarée par son nombre de périodes par an, jamais devinée. Les essais de la famille (``N`` et la
variance de leurs Sharpe) se lisent tous dans le registre : aucun essai n'est retiré après coup, gagnant ou perdant.
**Dépendance des essais** : des essais corrélés équivalent à moins d'essais indépendants ; le laboratoire n'estime pas
ce nombre effectif et prend ``N`` = tous les essais enregistrés, ce qui dégonfle davantage (choix prudent, consigné
dans chaque résultat : ``ALL_REGISTERED_TRIALS``, ``NO_REDUCTION_CONSERVATIVE``).

Choix prudents, consignés : ex aequo en échantillon, la première configuration ; ex aequo hors échantillon, la
configuration choisie n'est pas réputée les battre (rang plus bas, PBO plus haute) ; logit nul (médiane exacte) compté
comme surapprentissage ; lignes en surnombre retirées au **début** de la matrice (les plus anciennes) et comptées.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from itertools import combinations
from typing import Final, Literal

from .statistics import StatisticsError, finite_sample, normal_cdf, normal_ppf

EULER_MASCHERONI: Final = 0.5772156649015329
MAX_CSCV_BLOCKS: Final = 16
"""Au plus C(16, 8) = 12 870 partitions."""

TRIAL_COUNT_METHOD: Final = "ALL_REGISTERED_TRIALS"
DEPENDENCE_TREATMENT: Final = "NO_REDUCTION_CONSERVATIVE"

PboMetric = Literal["MEAN", "SHARPE"]


def _periods_per_year(periods_per_year: float) -> float:
    if not (math.isfinite(periods_per_year) and periods_per_year > 0):
        raise StatisticsError("nombre de périodes par an fini et positif, déclaré")
    return periods_per_year


def period_sharpe(annual: float, periods_per_year: float) -> float:
    """Sharpe annuel vers Sharpe par période (racine du nombre de périodes)."""
    return annual / math.sqrt(_periods_per_year(periods_per_year))


def annual_sharpe(per_period: float, periods_per_year: float) -> float:
    """Affichage seulement : aucun calcul de validation ne lit un Sharpe annualisé."""
    return per_period * math.sqrt(_periods_per_year(periods_per_year))


def period_variance(annual_variance: float, periods_per_year: float) -> float:
    """Variance annuelle des Sharpe des essais vers la variance par période."""
    return annual_variance / _periods_per_year(periods_per_year)


@dataclass(frozen=True, slots=True)
class SharpeEstimate:
    """Sharpe par période (écart-type à ``n - 1``), asymétrie et aplatissement (moments de population)."""

    sharpe: float
    observations: int
    skewness: float
    kurtosis: float


def sharpe_estimate(returns: Sequence[float | None]) -> SharpeEstimate:
    sample = finite_sample(returns, 3)
    n = len(sample)
    mean = math.fsum(sample) / n
    deviations = [value - mean for value in sample]
    m2 = math.fsum(d * d for d in deviations) / n
    if m2 == 0.0:
        raise StatisticsError("variance nulle : Sharpe indéfini")
    m3 = math.fsum(d**3 for d in deviations) / n
    m4 = math.fsum(d**4 for d in deviations) / n
    standard_deviation = math.sqrt(m2 * n / (n - 1))
    return SharpeEstimate(
        sharpe=mean / standard_deviation,
        observations=n,
        skewness=m3 / m2**1.5,
        kurtosis=m4 / (m2 * m2),
    )


def probabilistic_sharpe(estimate: SharpeEstimate, benchmark: float = 0.0) -> float:
    """Probabilité que le vrai Sharpe dépasse ``benchmark``, corrigée de l'asymétrie et de l'aplatissement."""
    sr = estimate.sharpe
    radicand = 1.0 - estimate.skewness * sr + (estimate.kurtosis - 1.0) / 4.0 * sr * sr
    if not radicand > 0.0:
        raise StatisticsError("Sharpe probabiliste indéfini : variance de l'estimateur non positive")
    if estimate.observations < 2:
        raise StatisticsError("Sharpe probabiliste : au moins 2 observations")
    return normal_cdf((sr - benchmark) * math.sqrt(estimate.observations - 1) / math.sqrt(radicand))


def expected_max_sharpe(n_trials: int, trial_sharpe_variance: float) -> float:
    """Espérance du maximum de ``n_trials`` Sharpe de vraie valeur nulle, de variance ``trial_sharpe_variance``."""
    if n_trials < 1:
        raise StatisticsError("au moins un essai")
    if not (math.isfinite(trial_sharpe_variance) and trial_sharpe_variance >= 0.0):
        raise StatisticsError("variance des Sharpe des essais finie et positive ou nulle")
    if n_trials == 1:
        return 0.0
    return math.sqrt(trial_sharpe_variance) * (
        (1.0 - EULER_MASCHERONI) * normal_ppf(1.0 - 1.0 / n_trials)
        + EULER_MASCHERONI * normal_ppf(1.0 - 1.0 / (n_trials * math.e))
    )


def trial_sharpe_variance(sharpes: Sequence[float]) -> float:
    """Variance (``n - 1``) des Sharpe des essais de la famille qui en ont un."""
    values = tuple(float(value) for value in sharpes)
    if len(values) < 2 or not all(math.isfinite(value) for value in values):
        raise StatisticsError("variance des Sharpe : au moins deux essais aux Sharpe finis")
    mean = math.fsum(values) / len(values)
    return math.fsum((value - mean) ** 2 for value in values) / (len(values) - 1)


@dataclass(frozen=True, slots=True)
class DeflatedSharpe:
    estimate: SharpeEstimate
    n_trials: int
    trial_sharpe_variance: float
    benchmark: float  # espérance du maximum sous l'hypothèse nulle
    probability: float  # DSR
    trial_count_method: str = TRIAL_COUNT_METHOD
    dependence_treatment: str = DEPENDENCE_TREATMENT


def deflated_sharpe(estimate: SharpeEstimate, *, n_trials: int, trial_sharpe_variance: float) -> DeflatedSharpe:
    """``n_trials`` : tous les essais enregistrés de la famille (abandonnés compris), lus dans le registre."""
    benchmark = expected_max_sharpe(n_trials, trial_sharpe_variance)
    return DeflatedSharpe(
        estimate=estimate,
        n_trials=n_trials,
        trial_sharpe_variance=trial_sharpe_variance,
        benchmark=benchmark,
        probability=probabilistic_sharpe(estimate, benchmark),
    )


@dataclass(frozen=True, slots=True)
class FamilyTrials:
    """Essais d'une famille, lus dans le registre : ``registered`` les compte tous (abandonnés, interrompus, futiles
    compris) ; ``sharpes`` donne le Sharpe par période de **chaque** essai exécuté qui en a un, aucun retiré."""

    family: str
    registered: int
    sharpes: tuple[float, ...]

    def __post_init__(self) -> None:
        if self.registered < 1 or len(self.sharpes) > self.registered:
            raise StatisticsError("essais de la famille : au moins un, et pas plus de Sharpe que d'essais enregistrés")
        if not all(math.isfinite(value) for value in self.sharpes):
            raise StatisticsError("Sharpe d'essai non fini")


def family_deflated_sharpe(estimate: SharpeEstimate, trials: FamilyTrials) -> DeflatedSharpe:
    """Sharpe dégonflé de l'essai ``estimate``, qui doit figurer parmi les essais de sa famille. Avec plusieurs essais
    enregistrés mais moins de deux Sharpe connus, la variance est inconnue : refus (jamais une variance supposée)."""
    if not any(math.isclose(estimate.sharpe, value, rel_tol=1e-12, abs_tol=1e-15) for value in trials.sharpes):
        raise StatisticsError("l'essai évalué ne figure pas parmi les essais enregistrés de sa famille")
    if trials.registered == 1:
        return deflated_sharpe(estimate, n_trials=1, trial_sharpe_variance=0.0)
    if len(trials.sharpes) < 2:
        raise StatisticsError("variance des Sharpe de la famille inconnue : moins de deux essais exécutés")
    return deflated_sharpe(
        estimate, n_trials=trials.registered, trial_sharpe_variance=trial_sharpe_variance(trials.sharpes)
    )


# --- PBO par CSCV -------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class PboResult:
    probability: float
    logits: tuple[float, ...]
    selected: tuple[int, ...]  # configuration choisie en échantillon, par partition
    partitions: int
    blocks: int
    metric: PboMetric
    rows_used: int
    rows_dropped: int  # les plus anciennes, pour des blocs égaux


def _performance(columns: Sequence[Sequence[float]], rows: Sequence[int], metric: PboMetric) -> list[float]:
    result: list[float] = []
    n = len(rows)
    for column in columns:
        values = [column[row] for row in rows]
        mean = math.fsum(values) / n
        if metric == "MEAN":
            result.append(mean)
            continue
        variance = math.fsum((value - mean) ** 2 for value in values) / (n - 1)
        if variance == 0.0:
            result.append(0.0 if mean == 0.0 else math.copysign(math.inf, mean))
        else:
            result.append(mean / math.sqrt(variance))
    return result


@dataclass(frozen=True, slots=True)
class CscvMatrix:
    """Matrice complète d'un univers comparable : mêmes périodes pour toutes les configurations, dans l'ordre."""

    configurations: tuple[str, ...]
    periods: tuple[datetime, ...]
    rows: tuple[tuple[float, ...], ...]


def cscv_matrix(series: Mapping[str, Mapping[datetime, float | None]]) -> CscvMatrix:
    """Construit la matrice depuis les résultats par période de chaque configuration. Échec explicite si une
    configuration n'a pas exactement les mêmes périodes que les autres, ou une valeur manquante ou non finie : aucune
    période n'est complétée ni retirée pour faire tenir la matrice."""
    if len(series) < 2:
        raise StatisticsError("CSCV : au moins deux configurations")
    configurations = tuple(sorted(series))
    periods = tuple(sorted(series[configurations[0]]))
    if not periods:
        raise StatisticsError("CSCV : aucune période")
    for name in configurations:
        if set(series[name]) != set(periods):
            raise StatisticsError(f"CSCV : univers non comparable, périodes différentes pour {name}")
    columns = {name: finite_sample([series[name][period] for period in periods], 1) for name in configurations}
    rows = tuple(tuple(columns[name][index] for name in configurations) for index in range(len(periods)))
    return CscvMatrix(configurations=configurations, periods=periods, rows=rows)


def probability_of_backtest_overfitting(
    matrix: Sequence[Sequence[float]], *, blocks: int, metric: PboMetric = "SHARPE"
) -> PboResult:
    """``matrix[t][n]`` : résultat de la configuration ``n`` à la période ``t`` (périodes communes, dans l'ordre)."""
    if metric not in ("MEAN", "SHARPE"):
        raise StatisticsError(f"indicateur de PBO inconnu : {metric}")
    if blocks < 2 or blocks % 2 or blocks > MAX_CSCV_BLOCKS:
        raise StatisticsError(f"CSCV : nombre de blocs pair, entre 2 et {MAX_CSCV_BLOCKS}")
    rows = [tuple(float(value) for value in row) for row in matrix]
    if not rows or len({len(row) for row in rows}) != 1 or len(rows[0]) < 2:
        raise StatisticsError("CSCV : matrice rectangulaire d'au moins deux configurations")
    if not all(math.isfinite(value) for row in rows for value in row):
        raise StatisticsError("CSCV : valeur non finie")
    block_rows = len(rows) // blocks
    if block_rows < 1 or (metric == "SHARPE" and block_rows * blocks // 2 < 2):
        raise StatisticsError("CSCV : trop peu de périodes pour le nombre de blocs")
    dropped = len(rows) - block_rows * blocks
    kept = rows[dropped:]
    columns = [[row[n] for row in kept] for n in range(len(kept[0]))]
    configurations = len(columns)
    logits: list[float] = []
    selected: list[int] = []
    for chosen in combinations(range(blocks), blocks // 2):
        inside = set(chosen)
        in_rows = [t for b in range(blocks) if b in inside for t in range(b * block_rows, (b + 1) * block_rows)]
        out_rows = [t for b in range(blocks) if b not in inside for t in range(b * block_rows, (b + 1) * block_rows)]
        in_sample = _performance(columns, in_rows, metric)
        best = max(range(configurations), key=lambda n: (in_sample[n], -n))  # ex aequo : la première
        out_sample = _performance(columns, out_rows, metric)
        rank = 1 + sum(1 for n in range(configurations) if out_sample[n] < out_sample[best])
        omega = rank / (configurations + 1)
        logits.append(math.log(omega / (1.0 - omega)))
        selected.append(best)
    return PboResult(
        probability=sum(1 for value in logits if value <= 0.0) / len(logits),
        logits=tuple(logits),
        selected=tuple(selected),
        partitions=len(logits),
        blocks=blocks,
        metric=metric,
        rows_used=len(kept),
        rows_dropped=dropped,
    )
