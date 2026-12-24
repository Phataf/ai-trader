"""Un refus d'import ne recopie jamais ce qu'il a lu : ni barre, ni manifeste, ni licence. Il nomme le fichier, la
ligne ou le champ et le motif. Données fictives ; ``MARK`` est le prix planté."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from tests.unit.test_cli_lab_import_histo_xm import arguments, licence_file
from tests.unit.test_lab_histo_xm_import import MONDAY, licence, server_lines, write_histo
from traderia.cli.app import app
from traderia.lab.data import CsvFormatError, TimeBasis, read_mt5_bars_csv
from traderia.lab.data.external import TimeConvention, bid_ask_candles_layout, read_layout_csv

pytestmark = pytest.mark.unit

MARK = "9.87654"
HEADER = "datetime,open,high,low,close,volume,spread,real_volume"
GOOD = "2025-01-06 10:00:00,9.87600,9.87700,9.87500,9.87650,3,12,0"
NAME = "EURUSD_M15.csv"

runner = CliRunner()


def _replaced(column: int, value: str) -> str:
    fields = GOOD.split(",")
    fields[column] = value
    return ",".join(fields)


def _read(path: Path) -> Any:
    return read_mt5_bars_csv(
        path, symbol="EURUSD", timeframe="M15", account_ref="ext-test", time_basis=TimeBasis("SERVER_NY_OFFSET", 7)
    )


@pytest.mark.parametrize(
    "row",
    [
        _replaced(0, MARK),
        _replaced(1, f"{MARK}x"),
        _replaced(2, f"{MARK}e999999999x"),
        _replaced(5, MARK),
        _replaced(6, MARK),
        _replaced(7, MARK),
        _replaced(0, "2025-03-09 09:30:00"),  # heure inexistante à New York
    ],
    ids=["time", "open", "high", "volume", "spread", "real-volume", "missing-hour"],
)
def test_a_refused_row_gives_its_line_and_reason_without_any_value(tmp_path: Path, row: str) -> None:
    path = tmp_path / NAME
    path.write_text(f"{HEADER}\n{GOOD}\n{row}\n", encoding="utf-8")
    issues = _read(path).issues
    assert [issue.line for issue in issues] == [3]
    assert issues[0].reason
    for value in (MARK, "9.87", "2025-03-09"):
        assert value not in issues[0].reason


@pytest.mark.parametrize(
    "header",
    [GOOD, f"{HEADER},{MARK}", f"datetime,{MARK}"],
    ids=["no-header", "unknown-column", "missing-columns"],
)
def test_a_wrong_header_gives_the_line_and_reason_without_any_value(tmp_path: Path, header: str) -> None:
    path = tmp_path / NAME
    path.write_text(f"{header}\n{GOOD}\n", encoding="utf-8")
    with pytest.raises(CsvFormatError, match="ligne 1") as raised:
        _read(path)
    assert "9.87" not in str(raised.value) and "2025-01-06" not in str(raised.value)


@pytest.mark.parametrize(
    "lines",
    [
        [f"{MARK},1,2,3,4,5"],  # en-tête inconnu
        ["Gmt time,Open,High,Low,Close,Volume", f"{MARK},1,2,1,1,0"],  # horodatage
        ["Gmt time,Open,High,Low,Close,Volume", f"06.01.2025 00:00:00.000,{MARK}x,2,1,1,0"],  # nombre
    ],
    ids=["header", "time", "number"],
)
def test_the_layout_reader_quotes_no_value(tmp_path: Path, lines: list[str]) -> None:
    path = tmp_path / "bid.csv"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        series = read_layout_csv(path, bid_ask_candles_layout("BID"), TimeConvention("UTC", 0))
    except CsvFormatError as error:
        text = str(error)
    else:
        text = " | ".join(issue.reason for issue in series.issues)
    assert text
    assert "9.87" not in text


def _refused(tmp_path: Path) -> str:
    """La commande à blanc : un refus traité (jamais une trace Python) et aucun prix planté."""
    result = runner.invoke(app, [*arguments(tmp_path), "--dry-run"])
    assert result.exit_code == 1, result.exit_code
    assert isinstance(result.exception, SystemExit), type(result.exception).__name__
    assert result.output.startswith("Refus : ")
    assert "9.87" not in result.output
    assert not (tmp_path / "catalog").exists()
    return result.output


def _rewrite_bars(directory: Path, lines: list[str]) -> None:
    bars = directory / NAME
    bars.write_text("\n".join(lines) + "\n", encoding="utf-8")
    path = directory / "manifest.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["files"][0] |= {"sha256": hashlib.sha256(bars.read_bytes()).hexdigest(), "returned": len(lines) - 1}
    path.write_text(json.dumps(manifest), encoding="utf-8")


@pytest.mark.parametrize(
    "first",
    [GOOD, f"{HEADER},{MARK}"],
    ids=["no-header", "unknown-column"],
)
def test_the_command_refuses_a_wrong_header_without_any_price(tmp_path: Path, first: str) -> None:
    licence_file(tmp_path)
    directory = write_histo(tmp_path / "histo", server_lines(MONDAY, 8))
    _rewrite_bars(directory, [first, GOOD, GOOD])
    assert "ligne 1" in _refused(tmp_path)


@pytest.mark.parametrize(
    "changes",
    [
        {"manifest_version": MARK},
        {"data_origin": MARK},
        {"result": MARK},
        {"symbol": MARK},
        {"account_ref": f"sim-{MARK}", "symbol": "XXX"},
        {"digits": MARK},
        {"quote_time_server": MARK},
        {"quote_window_ms": MARK},
        {"server_offset_measured_at": MARK},
        {MARK: 1},
        {"entry": {"timeframe": MARK}},
        {"entry": {"path": f"{MARK}.csv"}},
        {"entry": {"returned": MARK}},
        {"entry": {"requested": MARK}},
        {"entry": {"sha256": MARK}},
        {"entry": {MARK: 1}},
    ],
    ids=lambda changes: "-".join(changes.get("entry", changes)).replace(MARK, "key"),
)
def test_the_command_quotes_nothing_of_a_wrong_manifest(tmp_path: Path, changes: dict[str, Any]) -> None:
    licence_file(tmp_path)
    write_histo(tmp_path / "histo", server_lines(MONDAY, 8), **json.loads(json.dumps(changes)))
    _refused(tmp_path)


def _with_extra_file(directory: Path) -> None:
    (directory / f"{MARK}.csv").write_text("x", encoding="utf-8")


def _not_utf8(directory: Path) -> None:
    (directory / "manifest.json").write_bytes(b"\xff" + MARK.encode())


def _broken_json(directory: Path) -> None:
    (directory / "manifest.json").write_text("{" + MARK, encoding="utf-8")


@pytest.mark.parametrize("damage", [_with_extra_file, _not_utf8, _broken_json])
def test_the_command_quotes_nothing_of_a_damaged_folder(tmp_path: Path, damage: Callable[[Path], None]) -> None:
    licence_file(tmp_path)
    damage(write_histo(tmp_path / "histo", server_lines(MONDAY, 8)))
    _refused(tmp_path)


def _licence_bytes(**changes: str) -> bytes:
    fields = {key: yaml.safe_dump(value).split("\n")[0] for key, value in licence().model_dump(mode="json").items()}
    return "".join(f"{key}: {value}\n" for key, value in {**fields, **changes}.items()).encode()


@pytest.mark.parametrize(
    "content",
    [
        _licence_bytes(research_use=MARK),
        _licence_bytes(checked_at=f"x{MARK}"),  # un nombre seul serait lu comme un instant
        _licence_bytes(**{f'"{MARK}"': "1"}),
        _licence_bytes(storage=f"[{MARK}"),
        f"{MARK}\n".encode(),
        b"\xff" + MARK.encode(),
    ],
    ids=["boolean", "date", "unknown-key", "broken-yaml", "text", "not-utf8"],
)
def test_the_command_quotes_nothing_of_a_wrong_licence(tmp_path: Path, content: bytes) -> None:
    write_histo(tmp_path / "histo", server_lines(MONDAY, 8))
    (tmp_path / "licence.yaml").write_bytes(content)
    _refused(tmp_path)
