"""``traderia lab import-histo-xm`` sur un manifeste du compte de démo, le chemin de la vraie lecture : admis, puis
refusé par un contrôle d'import, rien d'écrit. Barres fictives, catalogue temporaire."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from tests.unit.test_cli_lab_import_histo_xm import arguments, files_under, licence_file
from tests.unit.test_lab_histo_xm_import import (
    LAST_OPEN,
    XM_DEMO_LABELS,
    YEAR_2024,
    _call_at,
    week_lines,
    write_histo,
)
from traderia.cli.app import app
from traderia.lab.data import DatasetCatalog

pytestmark = pytest.mark.unit

runner = CliRunner()


def _reading(tmp_path: Path, lines: list[str] | None = None, **changes: Any) -> None:
    licence_file(tmp_path)
    write_histo(tmp_path / "histo", lines or week_lines(*YEAR_2024), **{**XM_DEMO_LABELS, **changes})


def test_the_command_admits_a_coherent_demo_reading(tmp_path: Path) -> None:
    _reading(tmp_path)
    result = runner.invoke(app, arguments(tmp_path))
    assert result.exit_code == 0, result.output
    assert "XM_DEMO" in result.output
    assert "Contrôles d'import C1 à C7 passés" in result.output
    assert DatasetCatalog(tmp_path / "catalog").verify("histo-test-m15", "1.0.0") == []


@pytest.mark.parametrize("extra", [[], ["--dry-run"]], ids=["import", "dry-run"])
def test_the_command_refuses_a_stale_demo_reading_and_writes_nothing(tmp_path: Path, extra: list[str]) -> None:
    _reading(tmp_path, entry={"window_ms": _call_at(LAST_OPEN + timedelta(minutes=60))})
    before = files_under(tmp_path)
    result = runner.invoke(app, [*arguments(tmp_path), *extra])
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.output.startswith("Refus : contrôle d'import C5 : "), result.output
    assert ("rien n'a été importé" in result.output) == bool(extra)
    assert files_under(tmp_path) == before


def test_a_date_at_the_edge_of_the_calendar_in_a_demo_reading_is_a_refusal(tmp_path: Path) -> None:
    lines = week_lines(*YEAR_2024)
    lines[0] = ",".join(["0001-01-01 00:00:00", *lines[0].split(",")[1:]])
    _reading(tmp_path, lines)
    before = files_under(tmp_path)
    result = runner.invoke(app, arguments(tmp_path))
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)
    assert result.output.startswith("Refus : date hors de portée dans le CSV"), result.output
    assert files_under(tmp_path) == before
