"""CLI ``traderia db`` : garde-fous sans base ni Docker (jalon 1.2) — clé de point de contrôle jamais affichée ni
remplacée, sauvegardes et dépôts hors dépôt git, restauration jamais par-dessus la base en service."""

from __future__ import annotations

from pathlib import Path

import pytest
import typer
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


def test_import_needs_a_known_category_a_signed_proof_and_a_sink(store: MemoryStore, tmp_path: Path) -> None:
    """Sans clé de point de contrôle ni dépôt, rien n'est importé : la preuve de migration doit être signée."""
    legacy = tmp_path / "mandates.jsonl"
    legacy.write_text("", encoding="utf-8")
    base = ("import-chain", "--file", str(legacy), "--key-id", "ckpt-2026-12")
    code, out = run(*base, "--category", "inconnue", "--sink", str(tmp_path / "s"))
    assert code == 1 and "catégorie inconnue" in out
    code, out = run(*base, "--category", "mandates")
    assert code == 1 and "au moins un dépôt" in out
    code, out = run(*base, "--category", "mandates", "--offsite-sink", str(tmp_path / "s"))
    assert code == 1 and "absente du coffre" in out and "rien n'est importé" in out


def test_freshness_policy_is_read_from_configuration(tmp_path: Path) -> None:
    assert db_cli.load_freshness(Path("config/storage/checkpoints.yaml")).max_age_hours == 26
    assert db_cli.load_freshness(tmp_path / "absent.yaml").min_offsite_sinks == 1
    bad = tmp_path / "bad.yaml"
    bad.write_text("max_age_hours: 0\nmin_offsite_sinks: 1\n", encoding="utf-8")
    with pytest.raises(typer.Exit):
        db_cli.load_freshness(bad)
    bad.write_text("ignorer_la_fraicheur: true\n", encoding="utf-8")
    with pytest.raises(typer.Exit):
        db_cli.load_freshness(bad)


def test_a_checkpoint_key_equal_to_a_signer_key_is_refused(tmp_path: Path) -> None:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: PLC0415

    key = Ed25519PrivateKey.generate()
    ckpt, signers = tmp_path / "checkpoint", tmp_path / "signers"
    ckpt.mkdir()
    signers.mkdir()
    (ckpt / "ckpt-2026-12.pub").write_text(public_key_text(key), encoding="ascii")
    (signers / "owner-2026.pub").write_text(public_key_text(Ed25519PrivateKey.generate()), encoding="ascii")
    db_cli._distinct_keys(ckpt, signers)
    (signers / "gate-2026.pub").write_text(public_key_text(key), encoding="ascii")
    with pytest.raises(typer.Exit):
        db_cli._distinct_keys(ckpt, signers)
