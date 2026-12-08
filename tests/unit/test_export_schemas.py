"""Garde de ``scripts/export_schemas.py`` : l'export ne retire de schéma périmé que dans ``schemas/`` et
``schemas/api/``, jamais ailleurs (revue de la coordination du 2026-12-08)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

pytestmark = pytest.mark.unit

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "export_schemas.py"


@pytest.fixture
def export(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location("export_schemas_under_test", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "OUT", tmp_path / "schemas")
    monkeypatch.setattr(module, "API_OUT", tmp_path / "schemas" / "api")
    return module


def _touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}\n", encoding="utf-8")
    return path


def test_stale_api_schemas_are_removed_and_nothing_else(export: ModuleType, tmp_path: Path) -> None:
    stale = _touch(tmp_path / "schemas" / "api" / "Gone.schema.json")
    contract = _touch(tmp_path / "schemas" / "Contract.schema.json")
    outside = _touch(tmp_path / "Other.schema.json")
    nested = _touch(tmp_path / "schemas" / "api" / "sub" / "Deep.schema.json")
    note = _touch(tmp_path / "schemas" / "api" / "README.md")
    export.write(tmp_path / "schemas" / "api", {"Kept.schema.json": {"title": "Kept"}})
    assert not stale.exists()
    assert contract.exists() and outside.exists() and nested.exists() and note.exists()
    assert (tmp_path / "schemas" / "api" / "Kept.schema.json").exists()


def test_contract_export_never_touches_the_api_folder(export: ModuleType, tmp_path: Path) -> None:
    api = _touch(tmp_path / "schemas" / "api" / "Response.schema.json")
    export.write(tmp_path / "schemas", {"Contract.schema.json": {}})
    assert api.exists()


@pytest.mark.parametrize("where", ["", "schemas/other", "schemas/api/sub", "elsewhere"])
def test_export_outside_the_two_folders_is_refused(export: ModuleType, tmp_path: Path, where: str) -> None:
    victim = _touch(tmp_path / where / "Victim.schema.json")
    with pytest.raises(ValueError, match="export refusé"):
        export.write(tmp_path / where, {})
    assert victim.exists()


@pytest.mark.parametrize("name", ["../Escape.schema.json", "sub/Deep.schema.json", "Plain.json"])
def test_schema_names_cannot_leave_the_folder(export: ModuleType, tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError, match="nom de schéma refusé"):
        export.write(tmp_path / "schemas" / "api", {name: {}})
    assert not (tmp_path / "schemas" / "Escape.schema.json").exists()
