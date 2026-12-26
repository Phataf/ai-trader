"""Signature d'un plan de phase (ADR 0049) : la commande montre les plafonds, les pertes et la fin de campagne avant la
phrase de passe."""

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

from tests.factories import NOW
from tests.phase_plan_support import next_version, plan, rank, second_phase
from traderia.cli import app as cli
from traderia.core.contracts import RecettePhasePlan
from traderia.core.ports import FixedClock

pytestmark = pytest.mark.unit

PHRASE = "phrase-de-test-sans-valeur"
runner = CliRunner()


@pytest.fixture
def signer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(cli, "_clock", lambda: FixedClock(NOW))
    monkeypatch.setattr(cli, "ask_secret", lambda _prompt: PHRASE)
    private = Ed25519PrivateKey.generate()
    (tmp_path / "keys").mkdir()
    raw = private.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    (tmp_path / "keys" / "owner-2026.pub").write_text(base64.b64encode(raw).decode("ascii"), encoding="ascii")
    pem = private.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, BestAvailableEncryption(PHRASE.encode()))
    (tmp_path / "owner-2026.key.pem").write_bytes(pem)
    return tmp_path


def run(*args: str | Path) -> tuple[int, str]:
    result = runner.invoke(cli.app, ["doc", *(str(a) for a in args)])
    return result.exit_code, result.output


def sign(root: Path, document: RecettePhasePlan | dict[str, object], name: str, *options: str) -> tuple[int, str]:
    source = root / f"{name}.yaml"
    data = document.model_dump(mode="json") if isinstance(document, RecettePhasePlan) else document
    source.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    where = ("--in", source, "--out", root / f"{name}.json", "--key", root / "owner-2026.key.pem")
    return run("sign", "--type", "RecettePhasePlan", *where, *options)


def verify(root: Path, name: str, *options: str) -> tuple[int, str]:
    where = ("--in", root / f"{name}.json", "--keys", root / "keys")
    return run("verify", "--type", "RecettePhasePlan", *where, *options)


def test_the_first_plan_shows_what_the_owner_signs(signer: Path) -> None:
    code, out = sign(signer, plan(), "first")
    assert code == 0, out
    assert "Rattaché au mandat m1-demo, version 1." in out
    assert "phase 3 jours de trading, campagne 14 jours calendaires" in out
    assert "résultat attendu EXECUTED" in out
    assert "Plafond TRADE_REQUESTS (CAMPAIGN) : 1000" in out
    assert "Plafond OPENS (PHASE) : 12" in out
    assert "Horizon de la phase : SCALP." in out
    assert "Rang 2 : BUY EURUSD" in out and "risque estimé au stop 3 USD" in out
    assert "stop de 45 à 50 points, objectif de 495 à 500 points" in out
    assert "Somme des risques estimés au stop des rangs : 6 USD" in out
    assert "Fin calculée de la campagne : 2026-12-21 14:35 UTC" in out
    assert "les plafonds et la durée de toute la campagne" in out
    code, out = verify(signer, "first")
    assert code == 0, out


@pytest.mark.parametrize("later", ["version", "phase"])
def test_a_later_plan_does_not_invent_the_campaign_end(signer: Path, later: str) -> None:
    first = plan()
    document = next_version(first) if later == "version" else second_phase(first)
    code, out = sign(signer, document, later)
    assert code == 0, out
    assert "fixée par le premier plan" in out and "Fin calculée" not in out


def test_a_simulated_plan_never_serves_a_demo_account(signer: Path) -> None:
    code, out = sign(signer, plan(account_ref="sim-s01"), "sim", "--simulation")
    assert code == 0, out
    assert verify(signer, "sim", "--simulation")[0] == 0
    code, out = verify(signer, "sim")  # hors simulation, le plan simulé ne vaut rien
    assert (code, "xm-demo-*" in out) == (1, True)
    code, out = sign(signer, plan(account_ref="sim-s01"), "without-option")
    assert (code, "xm-demo-*" in out) == (1, True)
    code, out = sign(signer, plan(), "demo-with-option", "--simulation")  # l'option n'admet aucun compte XM
    assert (code, "compte de session" in out) == (1, True)
    assert not (signer / "demo-with-option.json").exists()
    assert sign(signer, plan(), "demo")[0] == 0
    code, out = verify(signer, "demo", "--simulation")
    assert (code, "compte de session" in out) == (1, True)


def test_a_planned_exit_is_refused_before_the_passphrase(signer: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    def ask(prompt: str) -> str:
        asked.append(prompt)
        return PHRASE

    monkeypatch.setattr(cli, "ask_secret", ask)
    code, out = sign(signer, plan(ranks=(rank(1, close_after_seconds=120),)), "exit")
    assert (code, "sortie prévue non exécutable" in out, asked) == (1, True, []), out
    assert not (signer / "exit.json").exists()


@pytest.mark.parametrize("options", [(), ("--simulation",)], ids=["xm", "simulation"])
def test_a_real_account_is_refused_with_and_without_the_option(signer: Path, options: tuple[str, ...]) -> None:
    data = plan().model_dump(mode="json")
    data["account_ref"] = "xm-real-a"
    code, out = sign(signer, data, "real", *options)
    assert (code, "non conforme à RecettePhasePlan" in out) == (1, True), out
    assert not (signer / "real.json").exists()
