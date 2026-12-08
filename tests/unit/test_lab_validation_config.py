"""Seuils préenregistrés (``config/lab/validation.yaml``) : chargeur typé, versions en ajout seul, empreintes
épinglées, aucune expérience enregistrée modifiée après coup (conditions de la coordination du 2026-12-07)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import yaml

from traderia.lab.validation import ValidationRuleError
from traderia.lab.validation.config import (
    DEFAULT_PATH,
    PINNED_SHA256,
    ValidationConfigFile,
    load_validation_config,
    version_sha256,
)

ADOPTED = datetime(2026, 12, 8, tzinfo=UTC)


def raw() -> dict:  # type: ignore[type-arg]
    data = yaml.safe_load(DEFAULT_PATH.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def write(tmp_path: Path, data: object) -> Path:
    path = tmp_path / "validation.yaml"
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def test_the_repository_file_loads_with_its_pinned_digest() -> None:
    config = load_validation_config()
    bound = config.versions["1"]
    assert bound.sha256 == PINNED_SHA256["1"]
    assert bound.thresholds.overfitting.pbo_max == Decimal("0.1")
    assert bound.thresholds.sequential.look_fractions == (Decimal("0.5"), Decimal("0.75"), Decimal("1.0"))
    assert bound.thresholds.walk_forward.mode == "ANCHORED"


def test_the_file_holds_no_secret_like_key() -> None:
    def keys(node: object) -> list[str]:
        if isinstance(node, dict):
            return [str(k).lower() for k in node] + [k for value in node.values() for k in keys(value)]
        return [k for item in node for k in keys(item)] if isinstance(node, list) else []

    for key in keys(raw()):
        assert not any(word in key for word in ("password", "secret", "token", "key", "credential"))


@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        ("overfitting", "unknown_threshold", 1),  # champ inconnu
        ("overfitting", "pbo_max", 0.9),  # hors bornes
        ("overfitting", "cscv_blocks", 7),  # impair
        ("overfitting", "dsr_min", 1.0),
        ("bootstrap", "resamples", 10),
        ("sequential", "look_fractions", [0.5, 0.9]),  # dernière différente de 1
        ("sequential", "look_fractions", [0.75, 0.5, 1.0]),
        ("walk_forward", "embargo_trading_days", 61),
        ("walk_forward", "mode", "EXPANDING"),
        ("random_baseline", "min_margin", -0.1),
    ],
)
def test_malformed_thresholds_are_refused_by_the_typed_loader(
    tmp_path: Path, section: str, key: str, value: object
) -> None:
    data = raw()
    data["versions"]["1"][section][key] = value
    with pytest.raises(ValidationRuleError, match="illisibles"):
        load_validation_config(write(tmp_path, data))


def test_an_adopted_version_cannot_be_edited_in_place(tmp_path: Path) -> None:
    data = raw()
    data["versions"]["1"]["overfitting"]["pbo_max"] = 0.2
    with pytest.raises(ValidationRuleError, match="modifiée"):
        load_validation_config(write(tmp_path, data))


def test_an_unpinned_or_removed_version_is_refused(tmp_path: Path) -> None:
    data = raw()
    data["versions"]["2"] = {**data["versions"]["1"], "adopted_at": "2027-01-01T00:00:00Z"}
    with pytest.raises(ValidationRuleError, match="non épinglée"):
        load_validation_config(write(tmp_path, data))
    with pytest.raises(ValidationRuleError, match="retirée"):
        load_validation_config(write(tmp_path, raw()), pinned={**PINNED_SHA256, "0": "a" * 64})


def test_a_new_version_never_changes_an_experiment_already_registered(tmp_path: Path) -> None:
    data = raw()
    second = {**data["versions"]["1"], "adopted_at": "2027-01-01T00:00:00Z"}
    second["overfitting"] = {**second["overfitting"], "pbo_max": 0.05}
    data["versions"]["2"] = second
    digest = version_sha256(ValidationConfigFile.model_validate(data).versions["2"])
    config = load_validation_config(write(tmp_path, data), pinned={**PINNED_SHA256, "2": digest})
    registered_before = config.for_registration(datetime(2026, 12, 20, tzinfo=UTC))
    assert (registered_before.version, registered_before.sha256) == ("1", PINNED_SHA256["1"])
    assert registered_before.thresholds.overfitting.pbo_max == Decimal("0.1")
    assert config.for_registration(datetime(2027, 2, 1, tzinfo=UTC)).version == "2"


def test_an_experiment_registered_before_any_threshold_is_not_judged() -> None:
    config = load_validation_config()
    assert config.for_registration(ADOPTED).version == "1"
    with pytest.raises(ValidationRuleError, match="aucun seuil"):
        config.for_registration(ADOPTED - timedelta(microseconds=1))


def test_an_unreadable_file_is_a_typed_refusal(tmp_path: Path) -> None:
    with pytest.raises(ValidationRuleError, match="illisibles"):
        load_validation_config(tmp_path / "absent.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_text("versions: [unclosed", encoding="utf-8")
    with pytest.raises(ValidationRuleError, match="illisibles"):
        load_validation_config(bad)
