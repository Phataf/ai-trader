"""Réglages des entrées XM : écrits, bornés, sans défaut, et tenables par les pièces qui les emploient."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
import yaml

from tests.simulated_service_support import ROOT
from traderia.config.loading import ConfigError
from traderia.config.simulation_service import load_simulation_service
from traderia.config.xm_entries import DEFAULT_XM_ENTRIES_PATH, XmEntries, load_xm_entries
from traderia.control_service.xm_symbol_turns import SymbolTurns
from traderia.mt5.quota_patience import BRIEF

pytestmark = pytest.mark.unit

SHIPPED = ROOT / DEFAULT_XM_ENTRIES_PATH
BOUNDS = {
    "spec_max_age_seconds": (10, 60),
    "margin_max_age_seconds": (10, 60),
    "most_symbols": (1, 10),
    "longest_wait_seconds": (10, 300),
    "validity_left_seconds": (5, 60),
}


def written(folder: Path, change: dict[str, Any], *, without: str | None = None) -> Path:
    values = yaml.safe_load(SHIPPED.read_text(encoding="utf-8")) | change
    values.pop(without, None)
    path = folder / "entries.yaml"
    path.write_text(yaml.safe_dump(values), encoding="utf-8")
    return path


def test_a_shipped_value_never_changes_alone() -> None:
    read = load_xm_entries(SHIPPED)
    assert read.model_dump() == {
        "spec_max_age_seconds": 60,
        "margin_max_age_seconds": 30,
        "most_symbols": 5,
        "longest_wait_seconds": 40,
        "validity_left_seconds": 10,
    }
    assert (read.longest_wait, read.validity_left) == (timedelta(seconds=40), timedelta(seconds=10))


def test_every_value_has_its_bounds_and_none_has_a_default(tmp_path: Path) -> None:
    assert set(BOUNDS) == set(XmEntries.model_fields)
    for name, (low, high) in BOUNDS.items():
        for kept in (low, high):
            assert getattr(load_xm_entries(written(tmp_path, {name: kept})), name) == kept
        for refused in (low - 1, high + 1, None, "x"):
            with pytest.raises(ConfigError):
                load_xm_entries(written(tmp_path, {name: refused}))
        with pytest.raises(ConfigError):
            load_xm_entries(written(tmp_path, {}, without=name))


def test_an_unknown_setting_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError):
        load_xm_entries(written(tmp_path, {"inconnu": 1}))


@pytest.mark.parametrize(("spec", "margin", "kept"), [(60, 30, 30), (20, 30, 20)])
def test_the_smaller_age_holds_for_what_is_read_together(spec: int, margin: int, kept: int, tmp_path: Path) -> None:
    read = load_xm_entries(written(tmp_path, {"spec_max_age_seconds": spec, "margin_max_age_seconds": margin}))
    assert read.facts_max_age == timedelta(seconds=kept)


def test_the_ages_are_those_the_simulation_judges_with() -> None:
    xm, simulated = load_xm_entries(SHIPPED), load_simulation_service(ROOT / "config/ops/simulation-service.yaml")
    assert xm.spec_max_age_seconds == simulated.reading.spec_max_age_seconds
    assert xm.margin_max_age_seconds == simulated.reading.margin_max_age_seconds


def test_the_lowest_ages_still_leave_time_for_a_pass_and_a_judgement(tmp_path: Path) -> None:
    lowest = {"spec_max_age_seconds": 10, "margin_max_age_seconds": 10}
    limit = load_xm_entries(written(tmp_path, lowest)).facts_max_age
    SymbolTurns(limit=limit, reading=BRIEF, judging=BRIEF, most=1, monotonic=lambda: 0.0)
