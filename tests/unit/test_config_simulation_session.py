"""Compte de la session simulée (``config/ops/sessions/sim-sNN.yaml``) : un fichier par session, lu par le producteur et
par le service de contrôle. Le compte qui a généré les barres (``sim-fake``) ne porte jamais une session."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from traderia.config.loading import ConfigError
from traderia.config.simulation_session import load_simulation_session

pytestmark = pytest.mark.unit

SESSIONS = Path(__file__).resolve().parents[2] / "config" / "ops" / "sessions"


def written(folder: Path, name: str, values: Any) -> Path:
    path = folder / f"{name}.yaml"
    path.write_text(yaml.safe_dump(values), encoding="utf-8", newline="\n")
    return path


@pytest.mark.parametrize("name", ["sim-s01", "sim-s09", "sim-s10", "sim-s99"])
def test_a_session_file_gives_its_account(tmp_path: Path, name: str) -> None:
    assert load_simulation_session(written(tmp_path, name, {"account_ref": name})).account_ref == name


def test_every_shipped_session_is_valid() -> None:
    shipped = sorted(SESSIONS.iterdir())
    assert shipped
    assert [load_simulation_session(path).account_ref for path in shipped] == [path.stem for path in shipped]


@pytest.mark.parametrize(
    "name",
    ["sim-s00", "sim-s1", "sim-s001", "sim-s100", "sim-fake", "sim-S01", "sim-s01 ", "xm-demo-a", "xm-real-a", ""],
)
def test_another_account_is_refused(tmp_path: Path, name: str) -> None:
    with pytest.raises(ConfigError, match="account_ref"):
        load_simulation_session(written(tmp_path, "sim-s01", {"account_ref": name}))


def test_a_file_named_after_another_session_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="nom du fichier"):
        load_simulation_session(written(tmp_path, "sim-s02", {"account_ref": "sim-s01"}))


@pytest.mark.parametrize("values", [{}, {"account_ref": "sim-s01", "mode": "DEMO"}, {"account_ref": 1}, ["sim-s01"]])
def test_a_missing_or_unknown_field_is_refused(tmp_path: Path, values: Any) -> None:
    with pytest.raises(ConfigError):
        load_simulation_session(written(tmp_path, "sim-s01", values))


def test_a_missing_file_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="illisible"):
        load_simulation_session(tmp_path / "sim-s01.yaml")
