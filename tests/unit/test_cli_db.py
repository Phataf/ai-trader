"""CLI ``traderia db`` : garde-fous sans base ni Docker (jalon 1.2) — clé de point de contrôle jamais affichée ni
remplacée, sauvegardes et dépôts hors dépôt git, restauration jamais par-dessus la base en service."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from tests.unit.test_cli import MemoryStore
from traderia.cli import app as cli
from traderia.cli import db as db_cli
from traderia.storage.checkpoints import load_checkpoint_public_keys, private_key_from_secret, public_key_text

runner = CliRunner()


def run(*args: str) -> tuple[int, str]:
    result = runner.invoke(cli.app, ["db", *args])
    return result.exit_code, result.output


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> MemoryStore:
    memory = MemoryStore()
    monkeypatch.setattr(db_cli, "open_secret_store", lambda kind, directory: ("memory", memory))
    return memory


def test_checkpoint_key_is_created_once_and_never_shown(store: MemoryStore, tmp_path: Path) -> None:
    public_dir = tmp_path / "keys"
    code, out = run("ckpt-keygen", "--key-id", "ckpt-2026-12", "--public-dir", str(public_dir))
    assert code == 0, out
    secret = store.values["ckpt.ckpt-2026-12"]
    assert secret not in out
    key = private_key_from_secret(secret)
    assert (public_dir / "ckpt-2026-12.pub").read_text(encoding="ascii").strip() == public_key_text(key)
    assert set(load_checkpoint_public_keys(public_dir)) == {"ckpt-2026-12"}
    code, out = run("ckpt-keygen", "--key-id", "ckpt-2026-12", "--public-dir", str(public_dir))
    assert code == 1 and "jamais remplacée" in out
    assert store.values["ckpt.ckpt-2026-12"] == secret
    assert run("ckpt-keygen", "--key-id", "owner-2026", "--public-dir", str(public_dir))[0] == 1


def test_backups_and_sinks_must_live_outside_a_git_repository(store: MemoryStore, tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    code, out = run("backup", "--out", str(repo / "backups"))
    assert code == 1 and "dépôt git refusé" in out
    store.values["ckpt.ckpt-2026-12"] = "x"
    code, out = run("checkpoint", "--key-id", "ckpt-2026-12")
    assert code == 1 and "--sink" in out


def test_restore_never_targets_the_service_database(store: MemoryStore, tmp_path: Path) -> None:
    manifest = tmp_path / "x.manifest.json"
    manifest.write_text("{}", encoding="utf-8")
    code, out = run("restore", str(manifest), "--into", "traderia_dev")
    assert code == 1 and "base en service" in out
