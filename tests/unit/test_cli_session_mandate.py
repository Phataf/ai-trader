"""Mandat d'une session simulée : signé et vérifié avec ``--simulation``, enregistré sur DEV-SIM seulement."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    BestAvailableEncryption,
    Encoding,
    PrivateFormat,
    PublicFormat,
)
from typer.testing import CliRunner

from tests.factories import NOW, mandate
from tests.simulation_support import SESSION, session_mandate
from traderia.cli import app as cli
from traderia.control.registry import mandate_registry
from traderia.core.contracts import Mandate
from traderia.core.ports import FixedClock
from traderia.core.provenance import EnvironmentKind
from traderia.storage.db.simulation import SimulationDatabaseRefusedError

pytestmark = pytest.mark.unit

PHRASE = "phrase-de-test-sans-valeur"
runner = CliRunner()


class Owner:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.keys = root / "keys"
        self.keys.mkdir()
        private = Ed25519PrivateKey.generate()
        raw = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        (self.keys / "owner-2026.pub").write_text(base64.b64encode(raw).decode("ascii"), encoding="ascii")
        self.key = root / "owner-2026.key.pem"
        self.key.write_bytes(
            private.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, BestAvailableEncryption(PHRASE.encode()))
        )

    def run(self, *args: str | Path) -> tuple[int, str]:
        result = runner.invoke(cli.app, ["doc", *(str(a) for a in args)])
        return result.exit_code, result.output

    def sign(self, document: Mandate, *options: str) -> tuple[int, str]:
        source = self.root / "mandate.yaml"
        source.write_text(yaml.safe_dump(document.model_dump(mode="json")), encoding="utf-8")
        where = ("--in", source, "--out", self.root / "signed.json", "--key", self.key)
        return self.run("sign", "--type", "Mandate", *where, *options)

    def verify(self, *options: str) -> tuple[int, str]:
        return self.run("verify", "--type", "Mandate", "--in", self.root / "signed.json", "--keys", self.keys, *options)

    def register(self) -> tuple[int, str]:
        return self.run("register-session", "--in", self.root / "signed.json", "--keys", self.keys)


@pytest.fixture
def owner(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Owner:
    monkeypatch.setattr(cli, "_clock", lambda: FixedClock(NOW))
    monkeypatch.setattr(cli, "ask_secret", lambda _prompt: PHRASE)
    monkeypatch.setattr(cli, "_simulation_engine", lambda: "devsim")
    monkeypatch.setattr(cli, "PgChainedStream", lambda engine, table, stream: tmp_path / f"{engine}-{table}-{stream}")
    return Owner(tmp_path)


def test_a_session_mandate_is_signed_checked_and_registered(owner: Owner) -> None:
    code, out = owner.sign(session_mandate(SESSION), "--simulation")
    assert code == 0, out
    assert owner.verify("--simulation")[0] == 0
    code, out = owner.register()
    assert (code, "DEV-SIM" in out, SESSION in out) == (0, True, True), out
    stored = mandate_registry(
        owner.root / "devsim-document_registry-control.mandates", environment=EnvironmentKind.SIMULATION
    )
    assert [entry.doc_id for entry in stored.entries()] == [SESSION]
    code, out = owner.register()
    assert (code, "rejeu" in out) == (1, True)


def test_a_session_mandate_is_refused_without_the_option(owner: Owner) -> None:
    code, out = owner.sign(session_mandate(SESSION))
    assert (code, "xm-demo-*" in out) == (1, True)
    assert owner.sign(session_mandate(SESSION), "--simulation")[0] == 0
    assert owner.verify()[0] == 1


def test_a_mandate_of_a_demo_account_is_refused_with_the_option(owner: Owner) -> None:
    code, out = owner.sign(mandate(), "--simulation")
    assert (code, "sim-s01" in out) == (1, True)
    assert owner.sign(mandate())[0] == 0
    assert owner.verify("--simulation")[0] == 1
    code, out = owner.register()
    assert (code, "sim-s01" in out) == (1, True)
    assert not list(owner.root.glob("devsim-*.jsonl"))


@pytest.mark.parametrize("doc_type", ["GlobalLossBudget", "RearmDocument"])
def test_the_option_only_exists_for_mandates(owner: Owner, doc_type: str) -> None:
    code, out = owner.run("verify", "--type", doc_type, "--in", owner.root / "none.json", "--simulation")
    assert (code, "ne concerne que les mandats" in out) == (1, True)


def test_another_database_is_refused(owner: Owner, monkeypatch: pytest.MonkeyPatch) -> None:
    owner.sign(session_mandate(SESSION), "--simulation")

    def refused() -> object:
        raise SimulationDatabaseRefusedError(("base sans type SIMULATION",))

    monkeypatch.setattr(cli, "_simulation_engine", refused)
    code, out = owner.register()
    assert (code, "base sans type SIMULATION" in out) == (1, True)
