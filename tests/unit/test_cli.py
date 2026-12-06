"""CLI d'administration (jalon 1.1, étape 8) : parcours complet sans réseau, garde-fous des secrets et du réel."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from tests.factories import NOW, mandate
from traderia.cli import app as cli
from traderia.core.contracts import TradingMode
from traderia.core.ports import FixedClock, SecretValue
from traderia.storage.audit import AuditLog

REPO = Path(__file__).resolve().parents[2]
PASSPHRASE = "phrase-de-test-sans-valeur"
runner = CliRunner()


@pytest.fixture(autouse=True)
def fixed_clock(monkeypatch: pytest.MonkeyPatch) -> FixedClock:
    clock = FixedClock(NOW)
    monkeypatch.setattr(cli, "_clock", lambda: clock)
    return clock


@pytest.fixture(autouse=True)
def outside_git(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Le répertoire temporaire peut se trouver sous un dépôt git du poste : le garde-fou est testé à part, sur une
    arborescence synthétique, pour ne pas dépendre de la machine."""
    real = cli._inside_git_repository
    monkeypatch.setattr(cli, "_inside_git_repository", lambda path: real(path, stop=tmp_path))


def answers(monkeypatch: pytest.MonkeyPatch, *values: str) -> None:
    it: Iterator[str] = iter(values)
    monkeypatch.setattr(cli, "ask_secret", lambda _prompt: next(it))


def run(*args: str | Path) -> tuple[int, str]:
    result = runner.invoke(cli.app, [str(a) for a in args])
    return result.exit_code, result.output


def write_mandate_yaml(path: Path, **over: object) -> None:
    path.write_text(yaml.safe_dump(mandate(**over).model_dump(mode="json"), allow_unicode=True), encoding="utf-8")


def test_owner_flow_generate_sign_verify_register(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    private_dir, keys = tmp_path / "owner-private", tmp_path / "keys"
    answers(monkeypatch, PASSPHRASE, PASSPHRASE)
    code, out = run("keys", "generate", "--key-id", "owner-2026", "--private-dir", private_dir, "--public-dir", keys)
    assert code == 0, out
    pem = (private_dir / "owner-2026.key.pem").read_bytes()
    assert b"ENCRYPTED PRIVATE KEY" in pem and PASSPHRASE.encode() not in pem

    write_mandate_yaml(tmp_path / "m1.yaml")
    answers(monkeypatch, PASSPHRASE)
    key = private_dir / "owner-2026.key.pem"
    code, out = run(
        "doc", "sign", "--type", "Mandate", "--in", tmp_path / "m1.yaml", "--out", tmp_path / "m1.json", "--key", key
    )
    assert code == 0, out

    code, out = run("doc", "verify", "--type", "Mandate", "--in", tmp_path / "m1.json", "--keys", keys)
    assert code == 0 and "owner-2026" in out

    windows = REPO / "config/control/evaluation_windows.yaml"
    args = ("doc", "register", "--type", "Mandate", "--in", tmp_path / "m1.json", "--registry", tmp_path / "reg.jsonl")
    code, out = run(*args, "--keys", keys, "--windows", windows)
    assert code == 0 and "immédiate" in out, out
    code, out = run(*args, "--keys", keys, "--windows", windows)
    assert code == 1 and "rejeu" in out


def test_wrong_passphrase_and_short_passphrase_are_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    answers(monkeypatch, "short", "short")
    code, _ = run(
        "keys", "generate", "--key-id", "owner-2026", "--private-dir", tmp_path / "p", "--public-dir", tmp_path / "k"
    )
    assert code == 1 and not (tmp_path / "k").exists()
    answers(monkeypatch, PASSPHRASE, PASSPHRASE)
    run("keys", "generate", "--key-id", "owner-2026", "--private-dir", tmp_path / "p", "--public-dir", tmp_path / "k")
    write_mandate_yaml(tmp_path / "m.yaml")
    answers(monkeypatch, "not-the-passphrase")
    code, out = run(
        "doc", "sign", "--type", "Mandate", "--in", tmp_path / "m.yaml", "--out", tmp_path / "m.json",
        "--key", tmp_path / "p/owner-2026.key.pem",
    )  # fmt: skip
    assert code == 1 and "phrase de passe" in out and not (tmp_path / "m.json").exists()


def test_private_key_is_refused_inside_a_git_repository(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "work" / ".git").mkdir(parents=True)
    answers(monkeypatch, PASSPHRASE, PASSPHRASE)
    target = tmp_path / "work" / "keys" / "private"
    code, out = run(
        "keys", "generate", "--key-id", "owner-2026", "--private-dir", target, "--public-dir", tmp_path / "k"
    )
    assert code == 1 and "dépôt git" in out and not target.exists()


def test_cli_never_signs_real_documents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    write_mandate_yaml(tmp_path / "real.yaml", mode=TradingMode.DEMO)
    text = (tmp_path / "real.yaml").read_text(encoding="utf-8").replace("mode: DEMO", "mode: REAL")
    (tmp_path / "real.yaml").write_text(text, encoding="utf-8")
    answers(monkeypatch, PASSPHRASE)
    code, out = run(
        "doc", "sign", "--type", "Mandate", "--in", tmp_path / "real.yaml", "--out", tmp_path / "r.json",
        "--key", tmp_path / "none.key.pem",
    )  # fmt: skip
    assert code == 1 and not (tmp_path / "r.json").exists()
    code, out = run(
        "doc",
        "sign",
        "--type",
        "RealUnlockDocument",
        "--in",
        tmp_path / "x",
        "--out",
        tmp_path / "y",
        "--key",
        tmp_path / "z",
    )
    assert code == 1 and "non pris en charge" in out


def test_expired_mandate_is_not_signed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fixed_clock: FixedClock
) -> None:
    write_mandate_yaml(tmp_path / "m.yaml", valid_until=NOW + timedelta(days=1))
    fixed_clock.advance(timedelta(days=2).total_seconds())
    code, out = run(
        "doc", "sign", "--type", "Mandate", "--in", tmp_path / "m.yaml", "--out", tmp_path / "m.json",
        "--key", tmp_path / "k.pem",
    )  # fmt: skip
    assert code == 1 and "expiré" in out


class MemoryStore:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, name: str) -> SecretValue:
        return SecretValue(self.values[name])

    def exists(self, name: str) -> bool:
        return name in self.values

    def set(self, name: str, value: SecretValue) -> None:
        self.values[name] = str(value.reveal())

    def delete(self, name: str) -> None:
        self.values.pop(name, None)


def test_vault_set_is_masked_confirmed_and_never_echoed(monkeypatch: pytest.MonkeyPatch) -> None:
    store = MemoryStore()
    monkeypatch.setattr(cli, "open_secret_store", lambda kind, directory: ("memory", store))
    secret = "fake-hmac-" + "z9" * 16
    answers(monkeypatch, secret, "different")
    code, _ = run("vault", "set", "hmac.order-hmac-2026-12")
    assert code == 1 and not store.values
    answers(monkeypatch, secret, secret)
    code, out = run("vault", "set", "hmac.order-hmac-2026-12")
    assert code == 0 and secret not in out and store.values["hmac.order-hmac-2026-12"] == secret
    code, out = run("vault", "check", "hmac.order-hmac-2026-12")
    assert code == 0 and secret not in out
    assert run("vault", "check", "hmac.absent")[0] == 1
    assert run("vault", "set", "../escape")[0] == 1


def test_audit_verify_reports_integrity_and_tampering(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, FixedClock(NOW), actor="cli")
    log.record("SYSTEM", "service.started")
    log.record("CONFIG", "mandate.registered", payload={"version": 1})
    code, out = run("audit", "verify", path)
    assert code == 0 and "2 événements" in out
    path.write_text(path.read_text(encoding="utf-8").replace("service.started", "service.stopped"), encoding="utf-8")
    assert run("audit", "verify", path)[0] == 1


def test_repository_configuration_passes_config_check() -> None:
    code, out = run("config", "check", "--root", REPO / "config")
    assert code == 0, out
    assert "Configuration valide" in out


def test_config_check_refuses_a_window_below_its_floor(tmp_path: Path) -> None:
    root = tmp_path / "config"
    (root / "control").mkdir(parents=True)
    (root / "demo/mandates").mkdir(parents=True)
    (root / "keys").mkdir()
    (root / "compliance.yaml").write_text("a: 1\n", encoding="utf-8")
    (root / "control/evaluation_windows.yaml").write_text("statistical_gate_min_trades: 30\n", encoding="utf-8")
    code, out = run("config", "check", "--root", root)
    assert code == 1 and "statistical_gate_min_trades" in out


def test_audit_verify_prints_and_checks_an_external_checkpoint(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path, FixedClock(NOW), actor="cli")
    log.record("SYSTEM", "service.started")
    code, out = run("audit", "verify", path)
    checkpoint = out.split("hors du poste : ")[1].strip()
    assert code == 0 and checkpoint.startswith("0:")
    log.record("SYSTEM", "service.stopped")
    assert run("audit", "verify", path, "--checkpoint", checkpoint)[0] == 0
    assert run("audit", "verify", path, "--checkpoint", "5:" + "ab" * 32)[0] == 1
    assert run("audit", "verify", path, "--checkpoint", "not-a-checkpoint")[0] == 1


def test_keys_check_confirms_a_restored_key_and_rejects_a_foreign_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key_id, folder in (("owner-2026", "a"), ("owner-2027", "b")):
        answers(monkeypatch, PASSPHRASE, PASSPHRASE)
        code, out = run(
            "keys", "generate", "--key-id", key_id, "--private-dir", tmp_path / folder, "--public-dir", tmp_path / "k"
        )  # fmt: skip
        assert code == 0 and "Empreinte SHA-256" in out
    restored = tmp_path / "restored.key.pem"
    restored.write_bytes((tmp_path / "a/owner-2026.key.pem").read_bytes())  # copie de sauvegarde restaurée
    answers(monkeypatch, PASSPHRASE)
    code, out = run("keys", "check", "--key", restored, "--public", tmp_path / "k/owner-2026.pub")
    assert code == 0 and "Correspondance vérifiée" in out and PASSPHRASE not in out
    answers(monkeypatch, PASSPHRASE)
    assert run("keys", "check", "--key", restored, "--public", tmp_path / "k/owner-2027.pub")[0] == 1
    answers(monkeypatch, "wrong-passphrase")
    assert run("keys", "check", "--key", restored, "--public", tmp_path / "k/owner-2026.pub")[0] == 1
