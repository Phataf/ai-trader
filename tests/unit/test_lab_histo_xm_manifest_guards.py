"""Gardes du manifeste HISTO-XM ajoutées après le premier incrément : version du format connue du lecteur, et nombre
de barres rendu égal aux lignes de données de chaque fichier (``requested`` au moins égal). Un fichier tronqué ou
complété est refusé. Les manifestes de ces tests sont ``SIMULATED`` et toutes les données sont fictives."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from traderia.core.contracts.lab import DatasetLicence
from traderia.core.ports import FixedClock
from traderia.lab.data import DatasetCatalog, LabDataError, TimeBasis
from traderia.lab.data.external import MANIFEST_NAME, import_histo_xm

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
HEADER = "datetime,open,high,low,close,tick_volume,spread,real_volume"
MONDAY = datetime(2025, 1, 6, 0, 0)  # noqa: DTZ001 - heure du serveur, sans fuseau


def lines(count: int, minutes: int = 15) -> list[str]:
    rows = []
    for index in range(count):
        moment = MONDAY + timedelta(minutes=minutes * index)
        o = 1.03 + 0.0001 * (index % 7)
        c = o + 0.00005
        rows.append(f"{moment:%Y-%m-%d %H:%M:%S},{o:.5f},{c + 0.00003:.5f},{o - 0.00003:.5f},{c:.5f},12,12,0")
    return rows


def file_entry(directory: Path, timeframe: str, data: list[str], raw: bytes | None = None) -> dict[str, Any]:
    """Écrit un fichier du collecteur et rend son entrée de manifeste exacte."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"EURUSD_{timeframe}.csv"
    path.write_bytes(raw if raw is not None else ("\n".join([HEADER, *data]) + "\n").encode())
    return {
        "timeframe": timeframe,
        "path": path.name,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "requested": 100000,
        "returned": len(data),
        "first_bar": data[0].split(",")[0],
        "last_bar": data[-1].split(",")[0],
        "window_ms": [1000, 1250],
    }


def write_histo(
    directory: Path,
    data: list[str],
    *,
    raw: bytes | None = None,
    others: tuple[dict[str, Any], ...] = (),
    **changes: Any,
) -> Path:
    entry = file_entry(directory, "M15", data, raw)
    entry.update(changes.pop("entry", {}))
    manifest: dict[str, Any] = {
        "manifest_version": "2",
        "module": "traderia.mt5.histo_launch",
        "module_version": "1.0.0",
        "data_origin": "SIMULATED",
        "symbol": "EURUSD",
        "digits": 5,
        "result": "OK",
        "account_ref": "sim-histo",
        "price_source": "sim-histo",
        "forming_bar_excluded": True,
        "server_utc_offset_seconds": 7200,
        "server_offset_measured_at": "2026-12-21T10:00:00Z",
        "quote_time_server": 1_797_854_400,  # 2026-12-21 12:00:00, heure du serveur
        "quote_window_ms": [1_797_847_200_000, 1_797_847_200_250],  # 10:00:00 UTC
        "files": [entry, *others],
    }
    manifest.update(changes)
    (directory / MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")
    return directory


def run_import(tmp_path: Path, directory: Path) -> Any:
    licence = DatasetLicence.model_validate(
        {
            "licence": "données fictives de test",
            "evidence": "tests/unit/test_lab_histo_xm_manifest_guards.py",
            "checked_at": NOW,
            "checked_by": "OWNER",
            "research_use": True,
            "storage": True,
        }
    )
    return import_histo_xm(
        DatasetCatalog(tmp_path / "catalog"),
        directory,
        dataset_id="histo-test-m15",
        version="1.0.0",
        title="Barres M15 fictives d'un collecteur simulé",
        timeframe="M15",
        time_basis=TimeBasis("SERVER_NY_OFFSET", 7),
        licence=licence,
        clock=FixedClock(NOW),
    )


@pytest.mark.parametrize("version", ["1", "3", "1.0", "2.0", 1, 2, None])
def test_an_unknown_manifest_version_is_refused(tmp_path: Path, version: object) -> None:
    directory = write_histo(tmp_path / "histo", lines(8), manifest_version=version)
    with pytest.raises(LabDataError, match="manifest_version"):
        run_import(tmp_path, directory)
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({"returned": 9}, "returned"),  # fichier tronqué : une ligne de moins que le nombre rendu
        ({"returned": 7}, "returned"),  # fichier complété : une ligne de plus
        ({"returned": "8"}, "returned"),
        ({"requested": 7}, "requested"),  # moins demandé que rendu
        ({"requested": True}, "requested"),
    ],
)
def test_the_returned_count_matches_the_data_lines(tmp_path: Path, entry: dict[str, Any], message: str) -> None:
    directory = write_histo(tmp_path / "histo", lines(8), entry=entry)
    with pytest.raises(LabDataError, match=message):
        run_import(tmp_path, directory)
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()


def test_exact_counts_are_accepted(tmp_path: Path) -> None:
    directory = write_histo(tmp_path / "histo", lines(8), entry={"requested": 8})
    descriptor, _ = run_import(tmp_path, directory)
    assert descriptor.row_count == 8


@pytest.mark.parametrize("field", ["returned", "requested"])
def test_a_boolean_count_is_refused_even_when_it_equals_one(tmp_path: Path, field: str) -> None:
    """``True`` vaut 1 en Python : sur un fichier d'une ligne, seule la garde de type le refuse."""
    directory = write_histo(tmp_path / "histo", lines(1), entry={field: True})
    with pytest.raises(LabDataError, match=field):
        run_import(tmp_path, directory)
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()


def test_every_file_of_the_manifest_is_counted_not_only_the_imported_one(tmp_path: Path) -> None:
    directory = tmp_path / "histo"
    minute = file_entry(directory, "M1", lines(5, minutes=1))
    minute["returned"] = 4  # seul le fichier M1, non importé, est faux
    write_histo(directory, lines(8), others=(minute,))
    with pytest.raises(LabDataError, match=r"EURUSD_M1\.csv.*returned"):
        run_import(tmp_path, directory)
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()


def test_a_bom_and_a_final_blank_line_do_not_change_the_count(tmp_path: Path) -> None:
    data = lines(8)
    raw = ("\ufeff" + "\n".join([HEADER, *data]) + "\n\n").encode()
    directory = write_histo(tmp_path / "histo", data, raw=raw)
    descriptor, _ = run_import(tmp_path, directory)
    assert descriptor.row_count == 8
