"""Date de coupure de l'import HISTO-XM (``before``) : seules les barres finies à cette date entrent au catalogue, les
suivantes restent dans le dossier et leurs prix ne sont pas lus. Les contrôles du dossier et de l'heure jugent toujours
le dossier entier. Données fictives."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pyarrow.parquet as pq
import pytest
from typer.testing import CliRunner

from tests.unit.test_cli_lab_import_histo_xm import arguments, files_under, licence_file
from tests.unit.test_lab_histo_xm_import import (
    MONDAY,
    XM_DEMO_LABELS,
    YEAR_2024,
    import_sample,
    server_lines,
    week_lines,
    write_histo,
)
from traderia.cli.app import app
from traderia.lab.data import DatasetCatalog, LabDataError

pytestmark = pytest.mark.unit

runner = CliRunner()

# 40 barres M15 depuis le lundi 00:00 du serveur, soit le dimanche 22:00 UTC : huit finissent au plus à minuit UTC.
CUT = datetime(2025, 1, 6, tzinfo=UTC)


def _reading(tmp_path: Path, lines: list[str] | None = None) -> Path:
    return write_histo(tmp_path / "histo", lines or server_lines(MONDAY, 40))


def _import(tmp_path: Path, directory: Path, name: str = "catalog", **options: Any) -> tuple[DatasetCatalog, Any, Any]:
    catalog = DatasetCatalog(tmp_path / name)
    descriptor, report = import_sample(catalog, directory, **options)
    return catalog, descriptor, report


def test_only_the_bars_ended_by_the_cut_enter_the_dataset(tmp_path: Path) -> None:
    catalog, descriptor, report = _import(tmp_path, _reading(tmp_path), before=CUT)
    assert (descriptor.row_count, report.rows_checked) == (8, 8)
    assert descriptor.period_end == CUT
    (companion,) = descriptor.companion_files
    raw = pq.read_table(catalog.version_dir(descriptor.dataset_id, descriptor.version) / companion.path)
    assert raw.num_rows == 8
    assert "2025-01-06 00:00 UTC gardées hors du jeu" in descriptor.notes
    assert "Barres tenues à l'écart : 32." in descriptor.notes
    assert catalog.verify(descriptor.dataset_id, descriptor.version) == []


def test_a_bar_that_ends_after_the_cut_stays_out(tmp_path: Path) -> None:
    _, descriptor, _ = _import(tmp_path, _reading(tmp_path), before=datetime(2025, 1, 5, 23, 50, tzinfo=UTC))
    assert descriptor.row_count == 7
    assert descriptor.period_end == datetime(2025, 1, 5, 23, 45, tzinfo=UTC)


def test_without_a_cut_nothing_is_said_or_held_back(tmp_path: Path) -> None:
    _, descriptor, _ = _import(tmp_path, _reading(tmp_path))
    assert descriptor.row_count == 40
    assert "Aucune barre retirée" in descriptor.notes
    assert "tenues à l'écart" not in descriptor.notes


def test_the_cut_changes_the_content_and_not_the_files_read(tmp_path: Path) -> None:
    directory = _reading(tmp_path)
    before = files_under(directory)
    _, whole, _ = _import(tmp_path, directory, "whole")
    _, cut, _ = _import(tmp_path, directory, "cut", before=CUT)
    assert cut.source_files == whole.source_files
    assert cut.source_ref == whole.source_ref
    assert cut.content_sha256 != whole.content_sha256
    assert files_under(directory) == before


def test_the_prices_held_back_are_never_read(tmp_path: Path) -> None:
    lines = server_lines(MONDAY, 40)
    fields = lines[20].split(",")
    lines[20] = ",".join([fields[0], "illisible", *fields[2:]])
    directory = _reading(tmp_path, lines)
    _, _, whole = _import(tmp_path, directory, "whole")
    _, descriptor, cut = _import(tmp_path, directory, "cut", before=CUT)
    assert "INVALID_ROW" in {finding.check for finding in whole.findings}
    assert "INVALID_ROW" not in {finding.check for finding in cut.findings}
    assert descriptor.row_count == 8


def test_the_import_checks_and_the_proof_still_judge_the_whole_reading(tmp_path: Path) -> None:
    lines = week_lines(*YEAR_2024)
    directory = write_histo(tmp_path / "histo", lines, **XM_DEMO_LABELS)
    limit = datetime(2024, 6, 24, tzinfo=UTC)
    _, descriptor, _ = _import(tmp_path, directory, title="Barres M15 fictives", before=limit)
    assert descriptor.period_end <= limit
    assert 0 < descriptor.row_count < len(lines)
    assert "Contrôles d'import C1 à C7 passés" in descriptor.notes  # la dernière barre lue reste celle du dossier
    assert "2024-10-27" in descriptor.notes  # semaine d'écart postérieure à la coupure : la preuve l'a jugée


@pytest.mark.parametrize(
    ("before", "reason"),
    [
        (datetime(2025, 1, 5, 22, 0, tzinfo=UTC), "aucune barre valide"),
        (CUT.replace(tzinfo=None), "sans fuseau"),
        (CUT.replace(second=1), "avec des secondes"),
        (CUT.replace(microsecond=1), "avec des secondes"),
        (CUT.replace(tzinfo=timezone(timedelta(seconds=30))), "avec des secondes"),
    ],
    ids=["before-the-first-bar", "naive", "seconds", "microseconds", "offset-with-seconds"],
)
def test_a_cut_that_cannot_be_applied_is_refused(tmp_path: Path, before: datetime, reason: str) -> None:
    catalog = DatasetCatalog(tmp_path / "catalog")
    with pytest.raises(LabDataError, match=reason):
        import_sample(catalog, _reading(tmp_path), before=before)
    assert not catalog.exists("histo-test-m15", "1.0.0")


@pytest.mark.parametrize("extra", [[], ["--dry-run"]], ids=["import", "dry-run"])
def test_the_command_cuts_and_says_so(tmp_path: Path, extra: list[str]) -> None:
    licence_file(tmp_path)
    _reading(tmp_path)
    before = files_under(tmp_path)
    result = runner.invoke(app, [*arguments(tmp_path, before="2025-01-06T00:00:00Z"), *extra])
    assert result.exit_code == 0, result.output
    assert "8 barres" in result.output
    assert "-> 2025-01-06 00:00" in result.output
    assert "Barres tenues à l'écart : 32." in result.output
    assert "1.03" not in result.output  # aucun prix
    assert (files_under(tmp_path) == before) == bool(extra)


@pytest.mark.parametrize(
    "value", ["2025-01-06T00:00:00", "demain", "2025-01-06T00:00:30Z"], ids=["naive", "unreadable", "seconds"]
)
def test_the_command_refuses_a_date_it_cannot_apply(tmp_path: Path, value: str) -> None:
    licence_file(tmp_path)
    _reading(tmp_path)
    before = files_under(tmp_path)
    result = runner.invoke(app, arguments(tmp_path, before=value))
    assert result.exit_code == 1, result.output
    assert result.output.startswith("Refus : "), result.output
    assert files_under(tmp_path) == before


def test_the_date_to_use_for_the_real_dataset_is_accepted(tmp_path: Path) -> None:
    licence_file(tmp_path)
    _reading(tmp_path)
    result = runner.invoke(app, [*arguments(tmp_path, before="2026-06-24T00:00:00Z"), "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "40 barres" in result.output  # la date est après ces données fictives : rien n'est tenu à l'écart
    assert "Barres tenues à l'écart : 0." in result.output
