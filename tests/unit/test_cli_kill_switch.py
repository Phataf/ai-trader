"""CLI de l'arrêt d'urgence (jalon 1.8.2) : arrêter sans question, réarmer au vu d'une enveloppe signée seulement."""

from __future__ import annotations

import base64
from datetime import timedelta
from pathlib import Path

import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from typer.testing import CliRunner

from tests.factories import NOW
from traderia.cli import app as cli
from traderia.cli import kill_switch as command
from traderia.core.contracts import RearmDocument
from traderia.core.contracts.enums import KillSwitchLevel
from traderia.core.ports import FixedClock
from traderia.core.signing import seal
from traderia.mt5.guardian_bridge import GuardianFiles, read_lock

pytestmark = pytest.mark.unit

A, B = "xm-demo-a", "xm-demo-b"
LOGINS = {A: 51234567, B: 51234568}
OWNER = Ed25519PrivateKey.generate()
runner = CliRunner()


class Desk:
    def __init__(self, root: Path, clock: FixedClock) -> None:
        self.root = root
        self.clock = clock
        self.common = root / "common"
        self.common.mkdir()
        self.journal = root / "state" / "kill_switch.jsonl"
        self.keys = root / "keys"
        self.keys.mkdir()
        public = OWNER.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        (self.keys / "owner-2026.pub").write_text(base64.b64encode(public).decode("ascii"), encoding="ascii")
        self.accounts = root / "accounts.yaml"
        entries = [
            {
                "account_ref": ref,
                "mode": "DEMO",
                "approach": "DETERMINISTIC",
                "login": login,
                "server": "Fictif-Demo",
                "terminal_path": "C:\\t\\terminal64.exe",
                "account_type": "STANDARD",
                "expected_currency": "USD",
                "expected_leverage": 1000,
                "secret_ref": f"{ref}.password",
            }
            for ref, login in LOGINS.items()
        ]
        self.accounts.write_text(yaml.safe_dump({"accounts": entries}), encoding="utf-8")

    def run(self, name: str, *args: str | Path) -> tuple[int, str]:
        base = ["kill-switch", name, "--journal", self.journal]
        if name != "init":
            base += ["--common", self.common, "--accounts", self.accounts]
        if name == "rearm":
            base += ["--keys", self.keys]
        result = runner.invoke(cli.app, [str(a) for a in (*base, *args)])
        assert not any(str(login) in result.output for login in LOGINS.values())
        return result.exit_code, result.output

    def lock(self, account: str = A) -> KillSwitchLevel | None:
        found = read_lock(GuardianFiles(self.common, LOGINS[account]))
        return None if found is None else found.level


@pytest.fixture
def desk(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Desk:
    clock = FixedClock(NOW)
    monkeypatch.setattr(command, "_clock", lambda: clock)

    def never(_prompt: str) -> str:
        raise AssertionError("aucune saisie de secret dans ces commandes")

    monkeypatch.setattr(cli, "ask_secret", never)
    return Desk(tmp_path, clock)


def test_stop_status_drafts_and_signed_rearm(desk: Desk) -> None:
    assert desk.run("init")[0] == 0
    code, out = desk.run("engage", "--level", "pause", "--reason", "essai", "--account", A)
    assert code == 0, out
    assert (desk.lock(A), desk.lock(B)) == (KillSwitchLevel.PAUSE_ENTRIES, None)
    code, out = desk.run("engage", "--level", "close-all", "--reason", "essai")
    assert code == 0, out
    assert desk.lock(B) is KillSwitchLevel.CLOSE_ALL_AND_LOCK

    code, out = desk.run("status")
    assert code == 0
    assert "CLOSE_ALL_AND_LOCK" in out
    assert "OWNER_CLI" in out

    drafts = desk.root / "drafts"
    code, out = desk.run("draft", "--out-dir", drafts)
    assert code == 0, out
    documents = [RearmDocument.model_validate(yaml.safe_load(p.read_text(encoding="utf-8"))) for p in drafts.iterdir()]
    assert len(documents) == 2  # un brouillon par arrêt, jamais un document groupé
    assert {d.account_refs for d in documents} == {(A,), (A, B)}
    for index, document in enumerate(documents):
        desk.clock.advance(1)
        envelope = desk.root / f"{index}.json"
        envelope.write_text(seal(document, OWNER, "owner-2026", desk.clock.now()).model_dump_json(), encoding="utf-8")
        code, out = desk.run("rearm", "--in", envelope)
        assert code == 0, out
    assert (desk.lock(A), desk.lock(B)) == (None, None)
    code, out = desk.run("rearm", "--in", desk.root / "0.json")
    assert code == 1
    assert "déjà utilisé" in out


def test_a_stop_works_without_an_initialised_journal_and_says_so(desk: Desk) -> None:
    code, out = desk.run("engage", "--level", "close-all", "--reason", "essai")
    assert code == 2  # l'arrêt est posé, mais pas complet
    assert "journal" in out
    assert desk.lock() is KillSwitchLevel.CLOSE_ALL_AND_LOCK
    code, out = desk.run("status")
    assert code == 2
    assert "CLOSE_ALL_AND_LOCK" in out


def test_the_status_says_unavailable_rather_than_none(desk: Desk) -> None:
    code, out = desk.run("status")
    assert code == 2
    assert "INDISPONIBLE" in out


def test_init_is_refused_twice(desk: Desk) -> None:
    assert desk.run("init")[0] == 0
    code, out = desk.run("init")
    assert code == 1
    assert "déjà" in out


def test_an_unsigned_or_expired_document_changes_nothing(desk: Desk) -> None:
    desk.run("init")
    desk.run("engage", "--level", "close-all", "--reason", "essai")
    drafts = desk.root / "drafts"
    desk.run("draft", "--out-dir", drafts)
    (draft,) = drafts.iterdir()
    assert desk.run("rearm", "--in", draft)[0] == 1
    document = RearmDocument.model_validate(yaml.safe_load(draft.read_text(encoding="utf-8")))
    envelope = desk.root / "late.json"
    envelope.write_text(seal(document, OWNER, "owner-2026", NOW).model_dump_json(), encoding="utf-8")
    desk.clock.advance(timedelta(hours=25).total_seconds())
    code, out = desk.run("rearm", "--in", envelope)
    assert code == 1
    assert "expiré" in out
    assert desk.lock() is KillSwitchLevel.CLOSE_ALL_AND_LOCK


def test_an_unknown_account_or_an_unfilled_file_is_refused(desk: Desk) -> None:
    desk.run("init")
    code, out = desk.run("engage", "--level", "pause", "--reason", "essai", "--account", "xm-demo-z")
    assert code == 1
    assert "xm-demo-z" in out
    example = Path(__file__).resolve().parents[2] / "config" / "demo" / "accounts.example.yaml"
    desk.accounts.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    code, out = desk.run("engage", "--level", "pause", "--reason", "essai")
    assert code == 1
    assert "aucun compte" in out


def test_no_command_takes_a_key_or_a_passphrase() -> None:
    for name in ("init", "engage", "status", "sync", "draft", "rearm"):
        output = runner.invoke(cli.app, ["kill-switch", name, "--help"]).output.lower()
        assert "phrase" not in output
        assert "--key " not in output
