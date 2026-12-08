"""Test principal préenregistré (``PrimaryTest``) appliqué à une série d'observations (jalon 2.4).

La statistique est celle de la spécification, rien d'autre ; une statistique inconnue, ou qui demande des données
absentes, est refusée (jamais remplacée par une autre). Le bootstrap prend ses paramètres dans les seuils en vigueur à
l'enregistrement et sa graine dans la spécification.
"""

from __future__ import annotations

from collections.abc import Sequence

from traderia.core.contracts.lab import ExperimentSpec

from .config import BootstrapThresholds
from .errors import ValidationRuleError
from .statistics import TestOutcome, block_bootstrap_mean, finite_sample, mean_t_test, paired_diff_t_test


def primary_test_outcome(
    spec: ExperimentSpec,
    values: Sequence[float | None],
    *,
    paired_with: Sequence[float | None] | None = None,
    bootstrap: BootstrapThresholds | None = None,
) -> TestOutcome:
    test = spec.primary_test
    if test is None:
        raise ValidationRuleError("étude descriptive : aucun test principal")
    if test.statistic == "mean-r-t-test":
        return mean_t_test(values, null_value=test.null_value, alternative=test.alternative)
    if test.statistic == "paired-diff-t-test":
        if paired_with is None:
            raise ValidationRuleError("test apparié sans la série de comparaison")
        return paired_diff_t_test(
            finite_sample(values, 2),
            finite_sample(paired_with, 2),
            null_value=test.null_value,
            alternative=test.alternative,
        )
    if test.statistic == "block-bootstrap-mean":
        if bootstrap is None:
            raise ValidationRuleError("bootstrap sans paramètres préenregistrés")
        return block_bootstrap_mean(
            values,
            null_value=test.null_value,
            alternative=test.alternative,
            block_length=bootstrap.block_length,
            resamples=bootstrap.resamples,
            seed=spec.seed,
        )
    raise ValidationRuleError(f"statistique du test principal inconnue : {test.statistic}")
