"""CLI ``traderia db`` : garde-fous sans base ni Docker (jalon 1.2) — clé de point de contrôle jamais affichée ni
remplacée, sauvegardes et dépôts hors dépôt git, restauration jamais par-dessus la base en service."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
import typer
from pydantic import ValidationError
from typer.testing import CliRunner

from tests.unit.test_cli import MemoryStore
from traderia.api import serve
from traderia.cli import app as cli
from traderia.cli import db as db_cli
from traderia.storage.checkpoints import load_checkpoint_public_keys, private_key_from_secret, public_key_text
from traderia.storage.db import logins, migrate
from traderia.storage.db.roles import ALL_SERVICE_ROLES
from traderia.storage.db.settings import DatabaseSettings, load_database_settings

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


# --- connexion des rôles : un seul à la fois, jamais par une migration ------------------------------------------------


class FakeEngine:
    """Moteur sans base : ``begin`` rend un jeton de connexion ; ce que la CLI demande est relevé ailleurs."""

    @contextmanager
    def begin(self) -> Iterator[object]:
        yield object()

    def dispose(self) -> None:
        return None


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, ...]]:
    calls: list[tuple[str, ...]] = []

    def end_sessions(_connection: object, role: str) -> int:
        calls.append(("end", role))
        return 0

    monkeypatch.setattr(db_cli, "make_engine", lambda *_a, **_k: FakeEngine())
    monkeypatch.setattr(migrate, "upgrade", lambda *_a, **_k: calls.append(("upgrade",)))
    monkeypatch.setattr(migrate, "current_revision", lambda _engine: "00NN")
    monkeypatch.setattr(logins, "open_login", lambda _c, role, password: calls.append(("open", role, password)))
    monkeypatch.setattr(logins, "close_login", lambda _c, role: calls.append(("close", role)))
    monkeypatch.setattr(logins, "end_sessions", end_sessions)
    monkeypatch.setattr(logins, "login_states", lambda _c: {"tia_ui": True, "tia_models": False})
    return calls


def test_a_secret_is_created_for_one_role_only_and_never_shown(
    store: MemoryStore, opened: list[tuple[str, ...]]
) -> None:
    code, out = run("role-secret", "tia_ui")
    assert code == 0, out
    assert set(store.values) == {"db.tia-ui"} and len(store.values["db.tia-ui"]) >= logins.MIN_PASSWORD_CHARS
    assert store.values["db.tia-ui"] not in out
    assert opened == []  # aucune connexion à la base


@pytest.mark.parametrize("role", ["tia_models", "tia_owner", "tia_inconnu", "postgres"])
def test_a_role_that_may_not_log_in_gets_neither_secret_nor_login(
    store: MemoryStore, opened: list[tuple[str, ...]], role: str
) -> None:
    code, out = run("role-secret", role)
    assert code == 1 and "aucun secret créé" in out and store.values == {}
    store.values["db." + role.replace("_", "-")] = "x" * 43  # même avec un secret posé autrement
    store.values["db.traderia"] = "y" * 43
    code, out = run("role-open", role)
    assert code == 1 and "connexion non ouverte" in out and opened == []


def test_an_existing_secret_is_kept_unless_replacement_is_confirmed(store: MemoryStore) -> None:
    store.values["db.tia-ui"] = "old"
    assert run("role-secret", "tia_ui")[0] == 0 and store.values["db.tia-ui"] == "old"
    refused = runner.invoke(cli.app, ["db", "role-secret", "tia_ui", "--replace"], input="n\n")
    assert refused.exit_code == 1 and store.values["db.tia-ui"] == "old"
    accepted = runner.invoke(cli.app, ["db", "role-secret", "tia_ui", "--replace"], input="y\n")
    assert accepted.exit_code == 0 and store.values["db.tia-ui"] != "old"
    assert store.values["db.tia-ui"] not in accepted.output
    store.values["db.traderia"] = "admin"
    code, out = run("role-secret", "traderia", "--replace")
    assert code == 1 and "ne se remplace pas" in out and store.values["db.traderia"] == "admin"


def test_a_migration_opens_no_role_even_when_every_secret_exists(
    store: MemoryStore, opened: list[tuple[str, ...]]
) -> None:
    for role in ("traderia", *ALL_SERVICE_ROLES):
        store.values["db." + role.replace("_", "-")] = "x" * 43
    code, out = run("migrate")
    assert code == 0, out
    assert opened == [("upgrade",)] and "aucune connexion de rôle modifiée" in out


def test_one_role_is_opened_then_closed_and_the_password_stays_hidden(
    store: MemoryStore, opened: list[tuple[str, ...]]
) -> None:
    store.values["db.traderia"] = "y" * 43
    assert run("role-open", "tia_ui")[0] == 1 and opened == []  # secret absent
    store.values["db.tia-ui"] = "x" * 43
    code, out = run("role-open", "tia_ui")
    assert code == 0 and opened == [("open", "tia_ui", "x" * 43)]
    assert "x" * 43 not in out and "fermées : tia_models" in out
    opened.clear()
    assert run("role-close", "tia_models")[0] == 0  # fermer reste permis pour tout rôle de service
    assert opened == [("close", "tia_models"), ("end", "tia_models")]


def test_the_api_and_the_database_refuse_the_same_weak_secrets() -> None:
    assert logins.MIN_PASSWORD_CHARS == serve.MIN_SECRET_CHARS
    assert logins.MIN_PASSWORD_DISTINCT_CHARS == serve.MIN_SECRET_DISTINCT_CHARS


def test_the_configuration_names_only_known_roles_and_opens_none_by_default() -> None:
    assert DatabaseSettings().login_roles == ()
    assert not {"tia_models", "tia_owner"} & set(load_database_settings().login_roles)
    with pytest.raises(ValidationError, match="inconnus"):
        DatabaseSettings(login_roles=("tia_inconnu",))
