"""``traderia lab import-histo-xm`` : importe un dossier HISTO-XM dans un catalogue hors dépôt, ou le montre sans rien
garder (``--dry-run``). La licence vient d'un fichier du propriétaire. Manifestes ``SIMULATED``, données fictives."""

from __future__ import annotations

import ast
import tempfile
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from tests.unit.test_lab_histo_xm_import import MONDAY, licence, server_lines, write_histo
from traderia.cli import lab_import
from traderia.cli.app import app
from traderia.lab.data import DatasetCatalog, LabDataError

pytestmark = pytest.mark.unit

runner = CliRunner()


def licence_file(tmp_path: Path, **changes: object) -> Path:
    path = tmp_path / "licence.yaml"
    path.write_text(yaml.safe_dump(licence(**changes).model_dump(mode="json")), encoding="utf-8")
    return path


def arguments(tmp_path: Path, **changes: object) -> list[str]:
    options: dict[str, object] = {
        "--catalog": tmp_path / "catalog",
        "--licence": tmp_path / "licence.yaml",
        "--dataset-id": "histo-test-m15",
        "--version": "1.0.0",
        "--title": "Barres M15 fictives",
        "--server-ny-offset": 7,
    }
    options.update({f"--{key.replace('_', '-')}": value for key, value in changes.items()})
    pairs = [str(item) for pair in options.items() for item in pair]
    return ["lab", "import-histo-xm", str(tmp_path / "histo"), *pairs]


@pytest.fixture
def reading(tmp_path: Path) -> Path:
    licence_file(tmp_path)
    return write_histo(tmp_path / "histo", server_lines(MONDAY, 40))


def files_under(folder: Path) -> list[str]:
    return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*"))


def test_the_dry_run_shows_the_import_and_keeps_nothing(tmp_path: Path, reading: Path) -> None:
    before = files_under(tmp_path)
    result = runner.invoke(app, [*arguments(tmp_path), "--dry-run"])
    assert result.exit_code == 0, result.output
    assert "À importer" in result.output
    assert "histo-test-m15 1.0.0" in result.output
    assert "40 barres" in result.output
    assert "1.03" not in result.output  # aucun prix
    assert files_under(tmp_path) == before


def test_the_import_registers_a_verifiable_dataset(tmp_path: Path, reading: Path) -> None:
    result = runner.invoke(app, arguments(tmp_path))
    assert result.exit_code == 0, result.output
    assert "Importé" in result.output
    assert DatasetCatalog(tmp_path / "catalog").verify("histo-test-m15", "1.0.0") == []
    assert files_under(reading) == ["EURUSD_M15.csv", "manifest.json"]  # le dossier de lecture reste tel quel


@pytest.mark.parametrize("extra", [[], ["--dry-run"]], ids=["import", "dry-run"])
def test_a_registered_version_is_refused(tmp_path: Path, reading: Path, extra: list[str]) -> None:
    assert runner.invoke(app, arguments(tmp_path)).exit_code == 0
    before = files_under(tmp_path)
    result = runner.invoke(app, [*arguments(tmp_path), *extra])
    assert result.exit_code == 1
    assert "version déjà enregistrée" in result.output
    assert files_under(tmp_path) == before


@pytest.mark.parametrize(
    ("changes", "message"),
    [({"checked_by": "LAB_AGENT"}, "propriétaire"), ({"storage": False}, "conservation")],
    ids=["not-owner", "no-storage"],
)
def test_the_licence_of_the_owner_is_required(
    tmp_path: Path, reading: Path, changes: dict[str, object], message: str
) -> None:
    licence_file(tmp_path, **changes)
    result = runner.invoke(app, arguments(tmp_path))
    assert result.exit_code == 1
    assert message in result.output
    assert not (tmp_path / "catalog" / "histo-test-m15").exists()


def test_a_missing_licence_file_is_a_refusal(tmp_path: Path, reading: Path) -> None:
    (tmp_path / "licence.yaml").unlink()
    result = runner.invoke(app, arguments(tmp_path))
    assert result.exit_code == 1
    assert result.output.startswith("Refus : ")


def test_a_folder_without_manifest_is_a_refusal(tmp_path: Path) -> None:
    licence_file(tmp_path)
    (tmp_path / "histo").mkdir()
    result = runner.invoke(app, arguments(tmp_path))
    assert result.exit_code == 1
    assert "manifest.json absent" in result.output


@pytest.mark.parametrize("marker", ["directory", "file"])
def test_a_catalog_inside_a_repository_is_refused(tmp_path: Path, reading: Path, marker: str) -> None:
    """Un dépôt porte ``.git`` : un dossier, ou un fichier dans un arbre de travail secondaire."""
    repository = tmp_path / "repository"
    repository.mkdir()
    if marker == "directory":
        (repository / ".git").mkdir()
    else:
        (repository / ".git").write_text("gitdir: elsewhere\n", encoding="utf-8")
    result = runner.invoke(app, arguments(tmp_path, catalog=repository / "var" / "catalog"))
    assert result.exit_code == 1
    assert "hors du dépôt" in result.output
    assert not (repository / "var").exists()


def test_a_catalog_inside_the_reading_folder_is_refused(tmp_path: Path, reading: Path) -> None:
    result = runner.invoke(app, arguments(tmp_path, catalog=reading / "catalog"))
    assert result.exit_code == 1
    assert "dossier de la lecture" in result.output
    assert not (reading / "catalog").exists()


def test_the_time_basis_is_never_assumed(tmp_path: Path, reading: Path) -> None:
    given = arguments(tmp_path)
    position = given.index("--server-ny-offset")
    result = runner.invoke(app, given[:position] + given[position + 2 :])
    assert result.exit_code == 2
    assert not (tmp_path / "catalog").exists()


@pytest.mark.parametrize("extra", [[], ["--dry-run"]], ids=["import", "dry-run"])
def test_a_refusal_in_the_middle_of_the_write_leaves_the_catalog_unchanged(
    tmp_path: Path, reading: Path, monkeypatch: pytest.MonkeyPatch, extra: list[str]
) -> None:
    assert runner.invoke(app, arguments(tmp_path)).exit_code == 0
    before = files_under(tmp_path / "catalog")

    def refuse(*_: object) -> None:  # le dernier pas : tous les fichiers de la version sont déjà écrits
        raise LabDataError("refus provoqué à l'enregistrement")

    monkeypatch.setattr(DatasetCatalog, "register", refuse)
    result = runner.invoke(app, [*arguments(tmp_path, version="1.0.1"), *extra])
    assert result.exit_code == 1
    assert "refus provoqué à l'enregistrement" in result.output
    assert ("rien n'a été importé" in result.output) == bool(extra)
    assert files_under(tmp_path / "catalog") == before


@pytest.mark.parametrize("outcome", [0, 1], ids=["shown", "refused"])
def test_the_dry_run_removes_the_folder_it_created_and_nothing_else(
    tmp_path: Path, reading: Path, monkeypatch: pytest.MonkeyPatch, outcome: int
) -> None:
    temporary = tmp_path / "temporary"
    temporary.mkdir()
    (temporary / "autre").write_text("à garder", encoding="utf-8")
    monkeypatch.setattr(tempfile, "tempdir", str(temporary))
    if outcome:
        (reading / "en_trop.csv").write_text("x", encoding="utf-8")
    result = runner.invoke(app, [*arguments(tmp_path), "--dry-run"])
    assert result.exit_code == outcome, result.output
    assert "rien n'a été importé" in result.output
    assert files_under(temporary) == ["autre"]
    assert not (tmp_path / "catalog").exists()


def test_an_incomplete_licence_is_refused(tmp_path: Path, reading: Path) -> None:
    complete = licence().model_dump(mode="json")
    del complete["checked_by"]
    (tmp_path / "licence.yaml").write_text(yaml.safe_dump(complete), encoding="utf-8")
    result = runner.invoke(app, arguments(tmp_path))
    assert result.exit_code == 1
    assert "checked_by" in result.output
    assert not (tmp_path / "catalog").exists()


def test_the_command_imports_nothing_that_reaches_the_terminal() -> None:
    tree = ast.parse(Path(lab_import.__file__).read_text(encoding="utf-8"))
    names = [node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)]
    names += [alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names]
    assert not [name for name in names if name.startswith(("traderia.mt5", "MetaTrader5", "traderia.vault"))]
