"""Références synthétiques figées des statistiques de validation (plan 2.4, incrément 6).

Données ``SIMULATED`` explicitement identifiées : séries tirées par ``random.Random`` (Mersenne Twister) à graine
fixe, jamais des données de marché ni une mesure XM. Les sorties figées dans
``tests/fixtures/lab/validation_reference.json`` détectent toute dérive numérique du moteur de validation (test t,
bootstrap par blocs, Sharpe dégonflé, PBO, bornes d'O'Brien-Fleming). Tolérance relative 1e-12, celle des contrôles
d'exactitude du jalon : les fonctions de ``math`` peuvent différer d'un ulp d'une plateforme à l'autre.

Régénérer (après un changement voulu, montré dans la PR) :
``uv run python -m tests.unit.test_lab_validation_reference``.
"""

from __future__ import annotations

import json
import math
import random
from pathlib import Path
from typing import Final

from traderia.lab.validation import (
    block_bootstrap_mean,
    deflated_sharpe,
    mean_t_test,
    obrien_fleming,
    probability_of_backtest_overfitting,
    sharpe_estimate,
    trial_sharpe_variance,
)

FIXTURE: Final = Path(__file__).resolve().parents[1] / "fixtures" / "lab" / "validation_reference.json"
SEED: Final = 20261208
HEADER: Final = {
    "data_origin": "SIMULATED",
    "description": "Références synthétiques des statistiques de validation (jalon 2.4) ; jamais des données de marché.",
    "generator": "tests/unit/test_lab_validation_reference.py::reference_outputs",
    "rng": "python-random-mt19937",
    "seed": SEED,
}


def _series(rng: random.Random, n: int, mean: float) -> list[float]:
    return [rng.gauss(mean, 1.0) for _ in range(n)]


def reference_outputs() -> dict[str, float]:
    rng = random.Random(SEED)  # noqa: S311 (données synthétiques de test, jamais cryptographiques)
    returns = _series(rng, 300, 0.08)
    trials = [_series(rng, 300, 0.0) for _ in range(9)]
    t_test = mean_t_test(returns, alternative="GREATER")
    boot = block_bootstrap_mean(returns, alternative="GREATER", block_length=5, resamples=999, seed=SEED)
    estimate = sharpe_estimate(returns)
    sharpes = [estimate.sharpe, *(sharpe_estimate(trial).sharpe for trial in trials)]
    dsr = deflated_sharpe(estimate, n_trials=len(sharpes), trial_sharpe_variance=trial_sharpe_variance(sharpes))
    configurations = [returns, *trials]
    matrix = [[series[row] for series in configurations] for row in range(300)]
    pbo = probability_of_backtest_overfitting(matrix, blocks=8)
    plan = obrien_fleming([0.5, 0.75, 1.0], 0.025)
    return {
        "t_statistic": t_test.statistic,
        "t_p_value": t_test.p_value,
        "bootstrap_p_value": boot.p_value,
        "sharpe": estimate.sharpe,
        "skewness": estimate.skewness,
        "kurtosis": estimate.kurtosis,
        "dsr_benchmark": dsr.benchmark,
        "dsr_probability": dsr.probability,
        "pbo": pbo.probability,
        "obf_boundary": plan.boundary,
        **{f"obf_z_{index}": z for index, z in enumerate(plan.z_boundaries)},
    }


def test_frozen_synthetic_references_are_reproduced() -> None:
    frozen = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert {key: frozen[key] for key in HEADER} == HEADER
    outputs = reference_outputs()
    assert set(outputs) == set(frozen["outputs"])
    drift = {
        key: (value, frozen["outputs"][key])
        for key, value in outputs.items()
        if not math.isclose(value, frozen["outputs"][key], rel_tol=1e-12, abs_tol=1e-15)
    }
    assert not drift, drift


if __name__ == "__main__":
    FIXTURE.write_text(
        json.dumps({**HEADER, "outputs": reference_outputs()}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
