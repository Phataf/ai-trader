"""Import HISTO-XM : le symbole du manifeste contre le nom déclaré pour son compte (``config/demo/symbols.yaml``), les
deux clés de cotation et les noms qui portent un ``#``. Fichiers fictifs ; un jeu refusé n'enregistre rien.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest

from tests.unit.test_lab_histo_xm_import import (
    MONDAY,
    NOW,
    XM_DEMO_LABELS,
    XM_SERVER_TIMES,
    YEAR_2024,
    import_sample,
    server_lines,
    week_lines,
    write_histo,
)
from traderia.config import symbols
from traderia.core.contracts import DataOrigin
from traderia.core.ports import FixedClock
from traderia.lab.data import DatasetCatalog, LabDataError
from traderia.lab.data.external import MANIFEST_NAME

pytestmark = pytest.mark.unit

BOTH = pytest.mark.parametrize("labels", [XM_DEMO_LABELS, {}], ids=[DataOrigin.XM_DEMO.value, "SIMULATED"])


def _refused(tmp_path: Path, directory: Path, message: str) -> None:
    with pytest.raises(LabDataError, match=message):
        import_sample(DatasetCatalog(tmp_path / "catalog"), directory, title="Barres M15 fictives")
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()


def _declare(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **names: str) -> None:
    lines = ["version: 1", "accounts:"]
    for account, symbol in names.items():
        lines += [
            f"  xm-demo-{account}:",
            '    "fx:EUR/USD":',
            f'      symbol: "{symbol}"',
            '      observed_on: "2026-12-21"',
            '      evidence: "constat visuel de test"',
        ]
    path = tmp_path / "symbols.yaml"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    monkeypatch.setattr(symbols, "SYMBOLS_FILE", path)


# --- nom exact, compte par compte ------------------------------------------------------------------------------------


@pytest.mark.parametrize("symbol", ["EURUSD", "EURUSDm", "EURUSD.", "EURUSD##", "eurusd#", "GBPUSD#"])
def test_an_xm_dataset_carries_exactly_the_declared_name(tmp_path: Path, symbol: str) -> None:
    labels = {**XM_DEMO_LABELS, "symbol": symbol}
    _refused(tmp_path, write_histo(tmp_path / "histo", server_lines(MONDAY, 8), **labels), "symbole")


def test_the_name_is_that_of_the_account_of_the_manifest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _declare(tmp_path, monkeypatch, a="EURUSD#", b="EURUSDm")
    labels = {**XM_DEMO_LABELS, "account_ref": "xm-demo-b", "price_source": "xm-demo-b-bid"}
    _refused(tmp_path, write_histo(tmp_path / "histo", server_lines(MONDAY, 8), **labels), "xm-demo-b")


def test_an_undeclared_account_is_refused(tmp_path: Path) -> None:
    labels = {**XM_DEMO_LABELS, "account_ref": "xm-demo-r", "price_source": "xm-demo-r-bid"}
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 8), **labels)
    _refused(tmp_path, directory, "aucun symbole déclaré pour xm-demo-r")


@pytest.mark.parametrize("symbol", ["EURUSD", "EURUSD#"])
def test_a_simulated_dataset_takes_the_plain_or_the_declared_name(tmp_path: Path, symbol: str) -> None:
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 8), symbol=symbol)
    descriptor, _ = import_sample(DatasetCatalog(tmp_path / "catalog"), directory)
    assert descriptor.symbols == (symbol,)


@pytest.mark.parametrize("symbol", ["EURUSDm", "EURUSD##", "GBPUSD", "GBPUSD#", None, 7])
def test_a_simulated_dataset_takes_no_other_name(tmp_path: Path, symbol: object) -> None:
    _refused(tmp_path, write_histo(tmp_path / "histo", server_lines(MONDAY, 8), symbol=symbol), "symbole")


@pytest.mark.parametrize(("symbol", "admitted"), [("EURUSD", True), ("EURUSDm", True), ("EURUSD#", False)])
def test_a_simulated_dataset_follows_the_declaration_of_account_a(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, symbol: str, admitted: bool
) -> None:
    _declare(tmp_path, monkeypatch, a="EURUSDm", b="EURUSD#")
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 8), symbol=symbol)
    if admitted:
        assert import_sample(DatasetCatalog(tmp_path / "catalog"), directory)[0].symbols == (symbol,)
    else:
        _refused(tmp_path, directory, "symbole")


@BOTH
def test_without_a_valid_declaration_nothing_is_imported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, labels: dict[str, Any]
) -> None:
    monkeypatch.setattr(symbols, "SYMBOLS_FILE", tmp_path / "absent.yaml")
    _refused(tmp_path, write_histo(tmp_path / "histo", server_lines(MONDAY, 8), **labels), "déclaration des symboles")


# --- manifeste de version 2 ------------------------------------------------------------------------------------------


@BOTH
def test_a_version_one_manifest_is_refused_whatever_its_origin(tmp_path: Path, labels: dict[str, Any]) -> None:
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 8), **labels)
    path = directory / MANIFEST_NAME
    manifest = json.loads(path.read_text(encoding="utf-8"))
    old = {key: value for key, value in manifest.items() if not key.startswith("quote_")} | {"manifest_version": "1"}
    assert len(old) == 13
    path.write_text(json.dumps(old), encoding="utf-8")
    _refused(tmp_path, directory, "quote_time_server")


@BOTH
@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("quote_time_server", True),
        ("quote_time_server", 1.5),
        ("quote_time_server", "1797854400"),
        ("quote_window_ms", None),
        ("quote_window_ms", 5),
        ("quote_window_ms", []),
        ("quote_window_ms", [1]),
        ("quote_window_ms", [1, 2, 3]),
        ("quote_window_ms", [1, True]),
        ("quote_window_ms", [1, 2.5]),
        ("quote_window_ms", ["1", "2"]),
    ],
)
def test_the_quote_keys_are_checked_by_type(tmp_path: Path, labels: dict[str, Any], key: str, value: object) -> None:
    _refused(tmp_path, write_histo(tmp_path / "histo", server_lines(MONDAY, 8), **{**labels, key: value}), key)


def test_an_unknown_quote_time_never_blocks(tmp_path: Path) -> None:
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 8), quote_time_server=None)
    descriptor, _ = import_sample(DatasetCatalog(tmp_path / "catalog"), directory)
    assert descriptor.row_count == 8


# --- trace de la déclaration, noms avec « # » ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lines", "labels"),
    [
        pytest.param(week_lines(*YEAR_2024), XM_DEMO_LABELS, id=DataOrigin.XM_DEMO.value),
        pytest.param(server_lines(MONDAY, 8), {}, id="SIMULATED"),
    ],
)
def test_the_notes_name_the_declaration_and_its_digest(
    tmp_path: Path, lines: list[str], labels: dict[str, Any]
) -> None:
    directory = write_histo(tmp_path / "histo", lines, **labels)
    descriptor, _ = import_sample(DatasetCatalog(tmp_path / "catalog"), directory, title="Barres M15 fictives")
    digest = hashlib.sha256(symbols.SYMBOLS_FILE.read_bytes()).hexdigest()
    assert f"config/demo/symbols.yaml, sha256 {digest}" in descriptor.notes
    if not labels:
        assert "xm" not in descriptor.notes.lower()


def test_a_name_with_a_hash_goes_through_the_catalog_and_comes_back(tmp_path: Path) -> None:
    catalog = DatasetCatalog(tmp_path / "catalog")
    descriptor, _ = import_sample(catalog, write_histo(tmp_path / "histo", server_lines(MONDAY, 40), symbol="EURUSD#"))
    assert descriptor.symbols == ("EURUSD#",)
    assert "EURUSD#_M15.csv" in {item.path for item in descriptor.source_files}
    (companion,) = descriptor.companion_files
    assert companion.path == XM_SERVER_TIMES
    assert pq.read_table(catalog.version_dir("histo-test-m15", "1.0.0") / XM_SERVER_TIMES).num_rows == 40
    assert catalog.verify("histo-test-m15", "1.0.0") == []
    store = catalog.market_store("histo-test-m15", "1.0.0", FixedClock(NOW))
    kept = {
        name: store.as_of("bars", NOW, origins=[DataOrigin.SIMULATED], symbol=name).num_rows
        for name in ("EURUSD#", "EURUSD")
    }
    assert kept == {"EURUSD#": 40, "EURUSD": 0}  # jamais rapprochés
