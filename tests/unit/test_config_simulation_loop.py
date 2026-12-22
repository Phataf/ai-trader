"""Réglages de la boucle du service simulé : ``config/ops/simulation-loop.yaml``, versionné et sans secret.

Chaque nombre de la boucle est ici, borné ; aucun n'a de valeur par défaut dans le code. Le délai entre deux passages
reste sous l'âge où le battement se dit dégradé (30 s, ``config/ops/heartbeat.yaml``).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from traderia.config.loading import ConfigError
from traderia.config.simulation_loop import DEFAULT_SIMULATION_LOOP_PATH, SimulationLoop, load_simulation_loop

pytestmark = pytest.mark.unit

GOOD: dict[str, Any] = {
    "pass_delay_seconds": 2,
    "quote_max_age_seconds": 10,
    "rebuild_retry_seconds": 5,
    "set_aside_retry_seconds": 60,
    "sweep_period_seconds": 10,
    "max_intents_per_pass": 1,
}


def written(tmp_path: Path, **changes: Any) -> Path:
    path = tmp_path / "loop.yaml"
    path.write_text(yaml.safe_dump({**GOOD, **changes}), encoding="utf-8")
    return path


def test_the_versioned_file_loads_and_takes_one_intent_per_pass() -> None:
    assert Path("config/ops/simulation-loop.yaml") == DEFAULT_SIMULATION_LOOP_PATH
    assert load_simulation_loop().max_intents_per_pass == 1


def test_a_pass_is_shorter_than_the_age_of_a_degraded_heartbeat() -> None:
    heartbeat = yaml.safe_load(Path("config/ops/heartbeat.yaml").read_text(encoding="utf-8"))
    longest = SimulationLoop.model_validate({**GOOD, "pass_delay_seconds": 10}).pass_delay_seconds
    assert longest < heartbeat["degraded_after_seconds"]


@pytest.mark.parametrize("name", sorted(GOOD))
def test_no_number_has_a_default(tmp_path: Path, name: str) -> None:
    path = tmp_path / "loop.yaml"
    path.write_text(yaml.safe_dump({k: v for k, v in GOOD.items() if k != name}), encoding="utf-8")
    with pytest.raises(ConfigError, match=name):
        load_simulation_loop(path)


@pytest.mark.parametrize(
    ("name", "lowest", "highest"),
    [
        ("pass_delay_seconds", 1, 10),
        ("quote_max_age_seconds", 2, 60),
        ("rebuild_retry_seconds", 1, 60),
        ("set_aside_retry_seconds", 5, 3600),
        ("sweep_period_seconds", 1, 60),
        ("max_intents_per_pass", 1, 20),
    ],
)
def test_each_number_is_bounded(tmp_path: Path, name: str, lowest: int, highest: int) -> None:
    others = {"rebuild_retry_seconds": 1, "set_aside_retry_seconds": 3600}
    for value in (lowest, highest):
        assert getattr(load_simulation_loop(written(tmp_path, **{**others, name: value})), name) == value
    for value in (lowest - 1, highest + 1):
        with pytest.raises(ConfigError, match=name):
            load_simulation_loop(written(tmp_path, **{**others, name: value}))


def test_a_set_aside_retry_shorter_than_a_rebuild_retry_is_refused(tmp_path: Path) -> None:
    assert load_simulation_loop(written(tmp_path, rebuild_retry_seconds=30, set_aside_retry_seconds=30))
    with pytest.raises(ConfigError):
        load_simulation_loop(written(tmp_path, rebuild_retry_seconds=31, set_aside_retry_seconds=30))


def test_an_unknown_key_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="integrity_period_seconds"):
        load_simulation_loop(written(tmp_path, integrity_period_seconds=600))
