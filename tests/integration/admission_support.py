"""Une expérience aux preuves recevables pour une admission (ADR 0036, amendement 1), dans un registre PostgreSQL.

Données fictives : une seule expérience, confirmatoire, dont l'exécution conclut et satisfait la porte 2."""

from __future__ import annotations

from typing import TYPE_CHECKING

from tests.contract.test_lab_contracts import TEST, merged
from tests.unit.test_lab_admission import GATE2, SCENARIOS
from tests.unit.test_lab_gate2_record import REGION
from traderia.core.contracts.lab import ExperimentSpec

if TYPE_CHECKING:
    from tests.integration.test_lab_registry_rules import Lab


def sound_experiment(world: Lab, *, strategy_version: str = "1.1.0") -> ExperimentSpec:
    spec = world.experiment(
        purpose="CONFIRMATORY", primary_test=merged(TEST, correction="HOLM"), strategy_version=strategy_version
    )
    run = world.run(spec)
    ((start, end),) = REGION
    world.registry.record_exposure(world.exposure(spec, run, role="EXPLORATION", start=start, end=end))
    world.result(spec, run, decision="SUPPORTED", n_observations=150, cost_scenarios=SCENARIOS, metrics=GATE2)
    return spec
