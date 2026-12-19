"""Protocole de la version 2 des seuils (N13-bis, décision du propriétaire du 2026-12-16).

- **Conformité d'une spécification** (``protocol_refusals``) : en exploration et en confirmation, le test principal
  est le bootstrap par blocs (option A), alpha au plus 5 %, au moins 200 trades hors échantillon dans la région de
  développement, au moins 30 trades pour la lecture du segment scellé. Une spécification non conforme n'est pas jugée.
  La qualification prospective (porte P2) et l'étude descriptive restent hors de ce protocole.
- **Témoin jugé sur sa distribution** (``witness_test``) : ``seeds`` témoins aléatoires, dérivés de la graine de
  l'expérience (``witness_seeds``), tournent sur les mêmes barres, les mêmes fenêtres et les mêmes coûts ; la valeur p
  ``(1 + #{témoins >= stratégie}) / (seeds + 1)`` est au plus ``p_max``. Une égalité compte contre la stratégie.

Rien ici ne baisse un seuil : les bornes sont dans le type des seuils (``config.FrozenThresholds``).
"""

from __future__ import annotations

import hashlib
import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Final

from traderia.core.contracts.lab import ExperimentSpec

from .config import BoundThresholds
from .errors import ValidationRuleError
from .statistics import finite_sample

WITNESS_SEED_DOMAIN: Final = "traderia.lab.validation.witness:v1"
_PROTOCOL_PURPOSES: Final = ("EXPLORATORY", "CONFIRMATORY")


def protocol_refusals(spec: ExperimentSpec, bound: BoundThresholds) -> tuple[str, ...]:
    """Écarts de la spécification au protocole de la version en vigueur ; vide pour la version 1 (ses propres
    règles), pour une étude descriptive et pour la qualification prospective."""
    thresholds = bound.thresholds
    test = spec.primary_test
    if not thresholds.protocol_v2 or test is None or spec.purpose not in _PROTOCOL_PURPOSES:
        return ()
    frozen, primary, sealed = thresholds.frozen, thresholds.primary, thresholds.sealed_segment
    if frozen is None or primary is None or sealed is None:  # exclu par le type ; garde pour mypy
        raise ValidationRuleError("protocole de la version 2 incomplet")
    refusals: list[str] = []
    if test.statistic != primary.statistic:
        refusals.append(f"test principal {test.statistic} : la version 2 impose {primary.statistic} (option A)")
    if test.alpha > float(frozen.alpha_max):
        refusals.append(f"alpha {test.alpha} au-dessus du seuil gelé {frozen.alpha_max}")
    if spec.purpose == "CONFIRMATORY":
        if spec.min_sample < sealed.min_trades:
            refusals.append(f"segment scellé : {sealed.min_trades} trades au moins (min_sample {spec.min_sample})")
    elif spec.min_sample < frozen.min_trades:
        refusals.append(f"région de développement : {frozen.min_trades} trades au moins (min_sample {spec.min_sample})")
    return tuple(refusals)


def witness_seeds(seed: int, count: int) -> tuple[int, ...]:
    """``count`` graines de témoin dérivées de la graine de l'expérience, distinctes, dans ``[0, 2**63)`` ; les
    premières ne dépendent pas de ``count``."""
    if count < 1:
        raise ValidationRuleError("au moins une graine de témoin")
    seeds = tuple(
        int.from_bytes(hashlib.sha256(f"{WITNESS_SEED_DOMAIN}:{seed}:{index}".encode()).digest()[:8], "big") >> 1
        for index in range(count)
    )
    if len(set(seeds)) != count:
        raise ValidationRuleError("graines de témoin en double")
    return seeds


@dataclass(frozen=True, slots=True)
class WitnessOutcome:
    """Position de la stratégie dans la distribution des témoins."""

    strategy_mean: float
    count: int
    at_least: int  # témoins dont la moyenne est au moins celle de la stratégie
    p_value: float
    p_max: float
    beaten: bool


def witness_test(strategy_mean: float, witness_means: Sequence[float], *, bound: BoundThresholds) -> WitnessOutcome:
    """Test exact de la question « le signal fait-il mieux qu'une entrée au hasard sur ces mêmes barres ? »."""
    baseline = bound.thresholds.random_baseline
    if baseline.seeds is None or baseline.p_max is None:
        raise ValidationRuleError(f"témoin sur sa distribution : version 2 des seuils (version {bound.version})")
    if not math.isfinite(strategy_mean):
        raise ValidationRuleError("moyenne de la stratégie non finie")
    values = finite_sample(witness_means, 1)
    if len(values) != baseline.seeds:
        raise ValidationRuleError(f"{len(values)} témoins au lieu des {baseline.seeds} préenregistrés")
    at_least = sum(1 for value in values if value >= strategy_mean)
    p_value = (1 + at_least) / (len(values) + 1)
    p_max = float(baseline.p_max)
    return WitnessOutcome(
        strategy_mean=strategy_mean,
        count=len(values),
        at_least=at_least,
        p_value=p_value,
        p_max=p_max,
        beaten=p_value <= p_max,
    )


__all__ = [
    "WITNESS_SEED_DOMAIN",
    "WitnessOutcome",
    "protocol_refusals",
    "witness_seeds",
    "witness_test",
]
