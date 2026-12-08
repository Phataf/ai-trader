"""Contrôle séquentiel à regards préenregistrés et futilité (jalon 2.4, incrément 4).

- **Regards** : aux fractions préenregistrées de ``min_sample`` (``config/lab/validation.yaml``), comptées en
  trades ou dans l'unité de l'échantillon (règle absolue 12) ; le regard ``k`` lit les ``n_k`` premières
  observations, ``n_k = ceil(fraction_k * min_sample)``.
- **Frontières d'O'Brien-Fleming** : sur l'échelle du mouvement brownien ``S_k = Z_k sqrt(t_k)``, frontière constante
  ``c`` ; ``Z_k >= c / sqrt(t_k)``. ``c`` est calculé pour un risque global ``alpha`` par intégration numérique
  récursive (Armitage, McPherson et Rowe, 1969 ; Jennison et Turnbull, 2000, chap. 19), règle de Simpson ; vérifié
  contre les constantes publiées. Frontières figées avant le premier regard.
- **Valeur p séquentielle** (ordre par étapes) : probabilité, sous l'hypothèse nulle, de franchir plus tôt, ou au même
  regard avec une statistique au moins aussi extrême. Valide sous l'hypothèse nulle : c'est elle qui entre dans Holm
  ou Benjamini-Hochberg.
- **Statistique** : le ``t`` du test principal, converti en ``z`` par la transformation intégrale exacte
  (``z = -Phi^-1(P(T > t))``). Le bootstrap n'a pas de regard intermédiaire (refus).
- **Futilité** (grammaire 1, ``traderia.lab.registry.futility``) : au premier regard où la fraction préenregistrée
  est atteinte, avant le regard final, puissance conditionnelle sous l'effet préenregistré ``D`` :
  ``CP = Q((c - s_k - theta (1 - t_k)) / sqrt(1 - t_k))``, ``theta = D / sigma * sqrt(n_K)``, ``sigma`` l'écart-type
  observé. Calculée pour l'analyse finale seule (approximation usuelle, consignée). ``CP < P`` : arrêt ``FUTILE``.

Une expérience arrêtée reste au registre avec son résultat ; un arrêt n'est jamais une autorisation de trading.
"""

from __future__ import annotations

import math
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache
from itertools import pairwise
from typing import Final, Literal

from traderia.lab.registry.futility import FutilityRule

from .statistics import Alternative, StatisticsError, finite_sample, mean_t_test, normal_ppf, normal_sf, student_t_sf

INTEGRATION_METHOD: Final = "recursive-simpson"
_TAIL: Final = 8.5  # écarts-types : masse négligée sous la grille (< 1e-16)
_MIN_INTERVALS: Final = 240
_MAX_INTERVALS: Final = 2400
_ROOT_TOLERANCE: Final = 1e-10

StopReason = Literal["EFFICACY", "FUTILITY"]


def _check_fractions(fractions: Sequence[float]) -> tuple[float, ...]:
    values = tuple(float(f) for f in fractions)
    if not values or any(not 0.0 < f <= 1.0 for f in values) or values[-1] != 1.0:
        raise StatisticsError("fractions d'information dans ]0, 1], la dernière égale à 1")
    if any(a >= b for a, b in pairwise(values)):
        raise StatisticsError("fractions d'information strictement croissantes")
    return values


def _density(s: float, variance: float) -> float:
    return math.exp(-s * s / (2.0 * variance)) / math.sqrt(2.0 * math.pi * variance)


def _grid(lower: float, upper: float, intervals: int) -> tuple[list[float], list[float]]:
    step = (upper - lower) / intervals
    points = [lower + i * step for i in range(intervals + 1)]
    weights = [step / 3.0 * (1 if i in (0, intervals) else 4 if i % 2 else 2) for i in range(intervals + 1)]
    return points, weights


def _intervals(width: float, smallest_sd: float) -> int:
    count = max(_MIN_INTERVALS, math.ceil(width / (smallest_sd / 10.0)))
    if count > _MAX_INTERVALS:
        raise StatisticsError("regards trop rapprochés pour l'intégration numérique")
    return count + count % 2


def crossing_probabilities(
    fractions: Sequence[float], bounds: Sequence[float], *, two_sided: bool
) -> tuple[float, ...]:
    """Probabilité, sous l'hypothèse nulle, de franchir pour la première fois au regard ``k`` la frontière
    ``bounds[k]`` (échelle ``S_k = Z_k sqrt(t_k)``) ; bilatéral : ``|S_k| >= bounds[k]``. Les frontières des regards
    intermédiaires sont positives ; la dernière peut être quelconque (valeur p séquentielle)."""
    times = tuple(float(f) for f in fractions)
    if not times or any(not 0.0 < t <= 1.0 for t in times):
        raise StatisticsError("fractions d'information dans ]0, 1]")
    if len(bounds) != len(times) or not all(math.isfinite(b) for b in bounds):
        raise StatisticsError("une frontière finie par regard")
    if any(b <= 0.0 for b in bounds[:-1]) or (two_sided and bounds[-1] < 0.0):
        raise StatisticsError("frontières intermédiaires positives ; bilatéral : frontière finale positive ou nulle")
    gaps = [times[0]] + [b - a for a, b in pairwise(times)]
    if any(gap <= 0.0 for gap in gaps):
        raise StatisticsError("fractions d'information strictement croissantes")
    smallest_sd = math.sqrt(min(gaps))
    sides = 2.0 if two_sided else 1.0
    result = [sides * normal_sf(bounds[0] / math.sqrt(times[0]))]
    if len(times) == 1:
        return tuple(result)
    lower = -bounds[0] if two_sided else -_TAIL * math.sqrt(times[0])
    points, weights = _grid(lower, bounds[0], _intervals(bounds[0] - lower, smallest_sd))
    density = [_density(s, times[0]) for s in points]
    for k in range(1, len(times)):
        sd = math.sqrt(gaps[k])
        bound = bounds[k]
        mass = [w * f for w, f in zip(weights, density, strict=True)]
        crossing = math.fsum(m * normal_sf((bound - s) / sd) for m, s in zip(mass, points, strict=True))
        if two_sided:
            crossing += math.fsum(m * normal_sf((bound + s) / sd) for m, s in zip(mass, points, strict=True))
        result.append(crossing)
        if k == len(times) - 1:
            break
        lower = -bound if two_sided else -_TAIL * math.sqrt(times[k])
        new_points, new_weights = _grid(lower, bound, _intervals(bound - lower, smallest_sd))
        density = [
            math.fsum(m * _density(u - s, gaps[k]) for m, s in zip(mass, points, strict=True)) for u in new_points
        ]
        points, weights = new_points, new_weights
    return tuple(result)


@dataclass(frozen=True, slots=True)
class LookPlan:
    """Frontières figées : ``boundary`` sur l'échelle brownienne, ``z_boundaries`` sur l'échelle des ``z``."""

    fractions: tuple[float, ...]
    alpha: float
    two_sided: bool
    boundary: float
    method: str = INTEGRATION_METHOD

    @property
    def z_boundaries(self) -> tuple[float, ...]:
        return tuple(self.boundary / math.sqrt(t) for t in self.fractions)


def obrien_fleming(fractions: Sequence[float], alpha: float, *, two_sided: bool = False) -> LookPlan:
    """Constante ``c`` telle que le risque global de franchir sous l'hypothèse nulle soit ``alpha`` (calcul mis en
    cache : un plan est déterministe)."""
    return _obrien_fleming(_check_fractions(fractions), float(alpha), two_sided)


@lru_cache(maxsize=256)
def _obrien_fleming(times: tuple[float, ...], alpha: float, two_sided: bool) -> LookPlan:
    if not 0.0 < alpha < 0.5:
        raise StatisticsError("alpha dans ]0, 0.5[")
    if len(times) == 1:
        quantile = normal_ppf(1.0 - (alpha / 2.0 if two_sided else alpha))
        return LookPlan(fractions=times, alpha=alpha, two_sided=two_sided, boundary=quantile)

    def excess(c: float) -> float:
        return math.fsum(crossing_probabilities(times, [c] * len(times), two_sided=two_sided)) - alpha

    low, high = 0.5, 8.0
    f_low, f_high = excess(low), excess(high)
    if not f_low > 0.0 > f_high:
        raise StatisticsError("frontière d'O'Brien-Fleming introuvable")
    side = 0
    for _ in range(200):  # fausse position, variante d'Illinois
        c = (low * f_high - high * f_low) / (f_high - f_low)
        f_c = excess(c)
        if abs(f_c) < 1e-14 or high - low < _ROOT_TOLERANCE:
            break
        if f_c > 0.0:
            low, f_low = c, f_c
            if side == 1:
                f_high /= 2.0
            side = 1
        else:
            high, f_high = c, f_c
            if side == -1:
                f_low /= 2.0
            side = -1
    return LookPlan(fractions=times, alpha=alpha, two_sided=two_sided, boundary=c)


def stagewise_p_value(plan: LookPlan, look: int, z: float) -> float:
    """Valeur p séquentielle d'un arrêt au regard ``look`` (base 0) avec la statistique ``z`` orientée vers
    l'alternative (bilatéral : ``|z|``) : franchissements antérieurs, plus ``S_look >= z sqrt(t_look)`` sans
    franchissement antérieur."""
    if not 0 <= look < len(plan.fractions):
        raise StatisticsError("regard hors du plan")
    observed = abs(z) if plan.two_sided else z
    times = plan.fractions[: look + 1]
    bounds = [plan.boundary] * look + [observed * math.sqrt(times[-1])]
    return min(1.0, math.fsum(crossing_probabilities(times, bounds, two_sided=plan.two_sided)))


def conditional_power(*, z: float, fraction: float, drift: float, final_boundary: float) -> float:
    """Puissance conditionnelle pour l'analyse finale : ``Q((c - s - theta (1 - t)) / sqrt(1 - t))``."""
    if not 0.0 < fraction < 1.0:
        raise StatisticsError("puissance conditionnelle : regard intermédiaire seulement")
    s = z * math.sqrt(fraction)
    return normal_sf((final_boundary - s - drift * (1.0 - fraction)) / math.sqrt(1.0 - fraction))


@dataclass(frozen=True, slots=True)
class LookRecord:
    index: int
    n: int
    fraction: float
    z: float
    z_boundary: float
    conditional_power: float | None = None


@dataclass(frozen=True, slots=True)
class SequentialOutcome:
    plan: LookPlan
    look_sizes: tuple[int, ...]
    looks: tuple[LookRecord, ...]
    stopped_at: int | None  # regard (base 0) de l'arrêt anticipé ou du regard final atteint
    reason: StopReason | None
    p_value: float | None  # séquentielle ; None si le regard final n'est pas atteint et rien n'a arrêté
    complete: bool  # regard final atteint, ou arrêt anticipé
    futility_grammar_version: str | None


def look_sizes(fractions: Sequence[float], min_sample: int) -> tuple[int, ...]:
    if min_sample < 2:
        raise StatisticsError("min_sample d'au moins 2 pour un regard")
    sizes = tuple(max(2, math.ceil(f * min_sample - 1e-9)) for f in _check_fractions(fractions))
    if any(a >= b for a, b in pairwise(sizes)):
        raise StatisticsError("deux regards tombent sur le même nombre d'observations")
    return sizes


def _oriented_z(values: Sequence[float], null_value: float, alternative: Alternative) -> tuple[float, float]:
    """``z`` orienté vers l'alternative, et l'écart-type de l'échantillon."""
    direction: Alternative = "LESS" if alternative == "LESS" else "GREATER"
    outcome = mean_t_test(values, null_value=null_value, alternative=direction)
    if outcome.df is None or outcome.standard_error is None:
        raise StatisticsError("test de Student sans degrés de liberté")
    oriented = outcome.statistic if direction == "GREATER" else -outcome.statistic
    # Transformation intégrale exacte, la queue la plus petite calculée directement (aucun 1 - p arrondi à 1) ;
    # une queue sous le plus petit flottant normal est bornée à celui-ci : z borné (environ 37,5), donc prudent.
    smaller_tail = max(student_t_sf(abs(oriented), outcome.df), sys.float_info.min)
    z = -normal_ppf(smaller_tail) if oriented >= 0 else normal_ppf(smaller_tail)
    return z, outcome.standard_error * math.sqrt(outcome.n)


def run_sequential(
    values: Sequence[float | None],
    *,
    min_sample: int,
    fractions: Sequence[float],
    alpha: float,
    alternative: Alternative,
    null_value: float = 0.0,
    futility: FutilityRule | None = None,
) -> SequentialOutcome:
    """Applique le plan aux observations dans leur ordre d'arrivée (trades dans l'ordre de clôture)."""
    sample = finite_sample(values, 0)
    sizes = look_sizes(fractions, min_sample)
    plan = obrien_fleming([n / sizes[-1] for n in sizes], alpha, two_sided=alternative == "TWO_SIDED")
    records: list[LookRecord] = []
    futility_checked = False
    for index, (n, t, z_bound) in enumerate(zip(sizes, plan.fractions, plan.z_boundaries, strict=True)):
        if len(sample) < n:
            break
        z, sigma = _oriented_z(sample[:n], null_value, alternative)
        statistic = abs(z) if plan.two_sided else z
        is_final = index == len(sizes) - 1
        power: float | None = None
        if (
            futility is not None
            and futility.kind == "CONDITIONAL_POWER"
            and not futility_checked
            and not is_final
            and futility.at_fraction is not None
            and n >= futility.at_fraction * min_sample
        ):
            futility_checked = True
            if futility.effect is None:
                raise StatisticsError("règle de puissance conditionnelle sans effet préenregistré")
            drift = futility.effect / sigma * math.sqrt(sizes[-1])
            power = conditional_power(z=statistic, fraction=t, drift=drift, final_boundary=plan.boundary)
        records.append(LookRecord(index=index, n=n, fraction=t, z=z, z_boundary=z_bound, conditional_power=power))
        if statistic >= z_bound:
            p_value = stagewise_p_value(plan, index, statistic)
            return _outcome(plan, sizes, records, index=index, reason="EFFICACY", p_value=p_value, futility=futility)
        if power is not None and futility is not None and futility.threshold is not None and power < futility.threshold:
            return _outcome(plan, sizes, records, index=index, reason="FUTILITY", p_value=None, futility=futility)
        if is_final:
            p_value = stagewise_p_value(plan, index, statistic)
            return _outcome(plan, sizes, records, index=index, reason=None, p_value=p_value, futility=futility)
    return SequentialOutcome(
        plan=plan,
        look_sizes=sizes,
        looks=tuple(records),
        stopped_at=None,
        reason=None,
        p_value=None,
        complete=False,
        futility_grammar_version=None if futility is None else futility.grammar_version,
    )


def _outcome(
    plan: LookPlan,
    sizes: tuple[int, ...],
    records: list[LookRecord],
    *,
    index: int,
    reason: StopReason | None,
    p_value: float | None,
    futility: FutilityRule | None,
) -> SequentialOutcome:
    return SequentialOutcome(
        plan=plan,
        look_sizes=sizes,
        looks=tuple(records),
        stopped_at=index,
        reason=reason,
        p_value=p_value,
        complete=True,
        futility_grammar_version=None if futility is None else futility.grammar_version,
    )
