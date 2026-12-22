"""``traderia lab import-histo-xm`` : un ``--server-ny-offset`` hors plage est un refus nommé, pas une trace Python.
Manifestes ``SIMULATED``, données fictives."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.unit.test_cli_lab_import_histo_xm import arguments, files_under, licence_file
from tests.unit.test_lab_histo_xm_import import MONDAY, server_lines, write_histo
from traderia.cli.app import app

pytestmark = pytest.mark.unit

runner = CliRunner()


@pytest.mark.parametrize("extra", [[], ["--dry-run"]], ids=["import", "dry-run"])
@pytest.mark.parametrize("offset", [99, -13])
def test_an_offset_out_of_range_is_a_named_refusal(tmp_path: Path, offset: int, extra: list[str]) -> None:
    licence_file(tmp_path)
    write_histo(tmp_path / "histo", server_lines(MONDAY, 40))
    assert runner.invoke(app, arguments(tmp_path)).exit_code == 0
    before = files_under(tmp_path)
    result = runner.invoke(app, [*arguments(tmp_path, version="1.0.1", server_ny_offset=offset), *extra])
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), repr(result.exception)  # un refus, pas une trace
    assert result.output.startswith("Refus : --server-ny-offset"), result.output
    assert "de -12 à 14" in result.output
    assert ("rien n'a été importé" in result.output) == bool(extra)
    assert files_under(tmp_path) == before
