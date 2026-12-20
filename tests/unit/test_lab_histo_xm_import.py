"""Chemin d'import des fichiers HISTO-XM (``import_histo_xm``) : manifeste lu par liste blanche, empreintes,
origine prise dans le manifeste et jamais en paramètre, étiquettes du collecteur, convention horaire déclarée, licence
du propriétaire exigée. Les manifestes de ces tests sont ``SIMULATED`` et toutes les données sont fictives."""

from __future__ import annotations

import hashlib
import inspect
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from traderia.core.contracts import DataOrigin
from traderia.core.contracts.lab import DatasetLicence
from traderia.core.ports import FixedClock
from traderia.lab.data import DatasetCatalog, IntegrityError, LabDataError, TimeBasis
from traderia.lab.data.external import MANIFEST_NAME, import_histo_xm

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
SERVER = TimeBasis("SERVER_NY_OFFSET", 7)
HEADER = "datetime,open,high,low,close,tick_volume,spread,real_volume"


def licence(**changes: Any) -> DatasetLicence:
    base: dict[str, Any] = {
        "licence": "données fictives de test",
        "evidence": "tests/unit/test_lab_histo_xm_import.py",
        "checked_at": NOW,
        "checked_by": "OWNER",
        "research_use": True,
        "storage": True,
    }
    return DatasetLicence.model_validate({**base, **changes})


def server_lines(start: datetime, count: int, *, flat_from: int | None = None) -> list[str]:
    """Barres M15 fictives à l'heure du serveur ; à partir de ``flat_from``, barres plates à volume nul."""
    lines = []
    close = 1.03005
    for index in range(count):
        moment = start + timedelta(minutes=15 * index)
        if flat_from is not None and index >= flat_from:
            o = h = low = c = close
            volume = 0
        else:
            o = 1.03 + 0.0001 * (index % 7)
            c = o + 0.00005
            h, low, volume = c + 0.00003, o - 0.00003, 10 + index % 5
        close = c
        lines.append(f"{moment:%Y-%m-%d %H:%M:%S},{o:.5f},{h:.5f},{low:.5f},{c:.5f},{volume},12,0")
    return lines


def write_histo(directory: Path, lines: list[str], **changes: Any) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    data = directory / "EURUSD_M15.csv"
    data.write_text("\n".join([HEADER, *lines]) + "\n", encoding="utf-8")
    entry: dict[str, Any] = {
        "timeframe": "M15",
        "path": data.name,
        "sha256": hashlib.sha256(data.read_bytes()).hexdigest(),
        "requested": 100000,
        "returned": len(lines),
        "first_bar": lines[0].split(",")[0],
        "last_bar": lines[-1].split(",")[0],
        "window_ms": [1000, 1250],
    }
    entry.update(changes.pop("entry", {}))
    manifest: dict[str, Any] = {
        "manifest_version": "1",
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
        "files": [entry],
    }
    manifest.update(changes)
    (directory / MANIFEST_NAME).write_text(json.dumps(manifest), encoding="utf-8")
    return directory


def import_sample(catalog: DatasetCatalog, directory: Path, **changes: Any) -> Any:
    options: dict[str, Any] = {
        "dataset_id": "histo-test-m15",
        "version": "1.0.0",
        "title": "Barres M15 fictives d'un collecteur simulé",
        "timeframe": "M15",
        "time_basis": SERVER,
        "licence": licence(),
        "clock": FixedClock(NOW),
    }
    options.update(changes)
    return import_histo_xm(catalog, directory, **options)


MONDAY = datetime(2025, 1, 6, 0, 0)  # noqa: DTZ001 - heure du serveur, sans fuseau


def test_the_origin_comes_from_the_manifest_never_from_a_parameter(tmp_path: Path) -> None:
    parameters = inspect.signature(import_histo_xm).parameters
    assert not {"data_origin", "account_ref", "price_source"} & set(parameters)  # le collecteur les donne
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 40))
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor, report = import_sample(catalog, directory)
    assert descriptor.data_origin is DataOrigin.SIMULATED
    assert report.data_origin is DataOrigin.SIMULATED
    assert descriptor.adapter == "histo-xm-csv"
    assert descriptor.account_ref == "sim-histo" and descriptor.price_source == "sim-histo"
    assert descriptor.period_start == datetime(2025, 1, 5, 22, 0, tzinfo=UTC)  # convention déclarée appliquée
    assert "New York +7" in descriptor.time_basis
    assert "7200" in descriptor.notes and "2026-12-21" in descriptor.notes  # écart mesuré par D12, conservé
    assert descriptor.licence is not None and descriptor.licence.checked_by == "OWNER"
    assert {f.path for f in descriptor.source_files} == {"EURUSD_M15.csv", MANIFEST_NAME}
    assert catalog.verify("histo-test-m15", "1.0.0") == []


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"extra": 1}, "clé"),
        ({"entry": {"extra": 1}}, "clé"),
        ({"result": "FAILED"}, "result"),
        ({"data_origin": None}, "origine"),
        ({"data_origin": "EXTERNAL_HISTORICAL"}, "origine"),
        ({"symbol": "GBPUSD"}, "symbole"),
        ({"entry": {"timeframe": "H1"}}, "M15"),
        ({"forming_bar_excluded": False}, "formation"),
        ({"server_utc_offset_seconds": None}, "D12"),
        ({"account_ref": "xm-demo-a"}, "sim-"),  # étiquette XM sur un manifeste simulé
        ({"price_source": "xm-demo"}, "sim-"),
        ({"account_ref": "ext-histo"}, "sim-"),
    ],
)
def test_the_manifest_is_read_by_whitelist(tmp_path: Path, changes: dict[str, Any], message: str) -> None:
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 8), **changes)
    with pytest.raises(LabDataError, match=message):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory)
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()


def test_files_must_match_the_manifest_exactly(tmp_path: Path) -> None:
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 8))
    (directory / "EURUSD_H1.csv").write_text(HEADER + "\n", encoding="utf-8")
    with pytest.raises(LabDataError, match=r"EURUSD_H1\.csv"):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory)
    (directory / "EURUSD_H1.csv").unlink()
    (directory / "EURUSD_M15.csv").unlink()
    with pytest.raises(LabDataError, match=r"EURUSD_M15\.csv"):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory)


def test_a_changed_file_refuses_the_import_and_leaves_nothing(tmp_path: Path) -> None:
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 8), entry={"sha256": "0" * 64})
    with pytest.raises(IntegrityError, match=r"EURUSD_M15\.csv"):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory)
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"time_basis": None}, "convention horaire"),
        ({"licence": licence(checked_by="LAB_AGENT")}, "propriétaire"),
        ({"licence": licence(storage=False)}, "conservation"),
    ],
)
def test_time_convention_and_licence_are_required(tmp_path: Path, changes: dict[str, Any], message: str) -> None:
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 8))
    with pytest.raises(LabDataError, match=message):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory, **changes)
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()


def test_closure_bars_are_reported_never_removed(tmp_path: Path) -> None:
    friday_evening = datetime(2025, 1, 10, 20, 0)  # noqa: DTZ001 - heure du serveur : vendredi 18:00 UTC
    lines = server_lines(MONDAY, 4 * 24 * 4) + server_lines(friday_evening, 30 * 4, flat_from=2)
    directory = write_histo(tmp_path / "histo", lines)
    descriptor, report = import_sample(DatasetCatalog(tmp_path / "catalog"), directory)
    assert descriptor.row_count == len(lines)
    assert "OUT_OF_SESSION" in {f.check for f in report.findings}


@pytest.mark.parametrize(
    ("account_ref", "price_source"),
    [
        ("sim-histo", "sim-histo"),
        ("sim-histo", "xm-demo-bid"),  # étiquettes du compte de démo A
        ("xm-demo-a", "sim-histo"),
    ],
)
def test_an_xm_demo_manifest_with_simulated_labels_is_refused(
    tmp_path: Path, account_ref: str, price_source: str
) -> None:
    directory = write_histo(
        tmp_path / "histo",
        server_lines(MONDAY, 8),
        data_origin="XM_DEMO",
        account_ref=account_ref,
        price_source=price_source,
    )
    with pytest.raises(LabDataError, match="xm-demo"):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory)
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()
