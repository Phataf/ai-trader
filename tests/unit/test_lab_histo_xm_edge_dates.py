"""Import HISTO-XM : une date au bord du calendrier (an 1, an 9999) dans un CSV est un refus typé, pas un débordement.
Manifestes ``SIMULATED``, données fictives."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from pathlib import Path

import pytest

from tests.unit.test_lab_histo_xm_import import MONDAY, _add_minutes, import_sample, server_lines, write_histo
from traderia.lab.data import DatasetCatalog, LabDataError
from traderia.lab.data.external.histo_xm import MANIFEST_NAME

pytestmark = pytest.mark.unit


def _put_date(directory: Path, name: str, row: int, value: str) -> None:
    """Remplace l'heure d'une barre du fichier ``name`` et remet le manifeste d'accord avec le fichier."""
    data = directory / name
    header, *lines = data.read_text(encoding="utf-8").splitlines()
    lines[row] = ",".join([value, *lines[row].split(",")[1:]])
    data.write_text("\n".join([header, *lines]) + "\n", encoding="utf-8")
    manifest = json.loads((directory / MANIFEST_NAME).read_text(encoding="utf-8"))
    (entry,) = [item for item in manifest["files"] if item["path"] == name]
    entry["sha256"] = hashlib.sha256(data.read_bytes()).hexdigest()
    entry["first_bar"] = lines[0].split(",")[0]
    entry["last_bar"] = lines[-1].split(",")[0]
    (directory / MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")


@pytest.mark.parametrize(
    ("unit", "row", "value"),
    [
        pytest.param("M15", 0, "0001-01-01 00:00:00", id="M15-year-1"),
        pytest.param("M15", -1, "9999-12-31 23:45:00", id="M15-year-9999"),
        pytest.param("M1", 0, "0001-01-01 00:00:00", id="M1-year-1"),
    ],
)
def test_a_date_at_the_edge_of_the_calendar_is_a_typed_refusal(tmp_path: Path, unit: str, row: int, value: str) -> None:
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 40))
    if unit == "M1":
        _add_minutes(directory, datetime.fromisoformat("2025-01-06 00:00:00"))
    _put_date(directory, f"EURUSD_{unit}.csv", row, value)
    with pytest.raises(LabDataError, match=f"date hors de portée dans le CSV : {value}"):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory, timeframe=unit)
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()
