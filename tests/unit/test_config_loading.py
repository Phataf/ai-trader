"""Chargement des configurations et des documents signés (jalon 1.1, étape 4 ; AC1-04, AC1-09, AC1-32)."""

from __future__ import annotations

import base64
import json
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from tests.factories import NOW, mandate
from traderia.config import (
    ConfigError,
    DocumentRefusedError,
    load_envelope,
    load_evaluation_windows,
    load_public_keys,
    load_yaml_model,
    verify_document,
)
from traderia.core.contracts import (
    EvaluationWindows,
    GlobalLossBudget,
    KillSwitchLevel,
    Mandate,
    RealUnlockDocument,
    RearmDocument,
    TradingMode,
)
from traderia.core.safety import RealTradingLockedError
from traderia.core.signing import SignatureError, seal

REPO = Path(__file__).resolve().parents[2]
OWNER = Ed25519PrivateKey.generate()
OWNER_ID = "owner-2026"


def write_pub(directory: Path, key_id: str, key: Ed25519PrivateKey) -> None:
    raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    (directory / f"{key_id}.pub").write_text(base64.b64encode(raw).decode() + "\n", encoding="ascii")


@pytest.fixture
def keys_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "keys"
    directory.mkdir()
    write_pub(directory, OWNER_ID, OWNER)
    return directory


# --- YAML -----------------------------------------------------------------------------------------------------------


def test_repository_evaluation_windows_load_and_match_floors() -> None:
    windows = load_evaluation_windows(REPO / "config/control/evaluation_windows.yaml")
    assert windows == EvaluationWindows()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("technical_gate_trading_days", 19),
        ("statistical_gate_min_trades", 149),
        ("mandate_increase_delay_hours", 23),
        ("canary_min_real_trades", 10),
    ],
)
def test_evaluation_window_below_its_floor_is_refused(tmp_path: Path, field: str, value: int) -> None:
    path = tmp_path / "windows.yaml"
    path.write_text(f"{field}: {value}\n", encoding="utf-8")
    with pytest.raises(ConfigError, match=field):
        load_evaluation_windows(path)


def test_yaml_duplicate_keys_unknown_fields_and_non_mappings_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "w.yaml"
    path.write_text("futility_check_trades: 100\nfutility_check_trades: 50\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="clé en double"):
        load_evaluation_windows(path)
    path.write_text("cycles_before_gate: 2\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_evaluation_windows(path)
    path.write_text("- 1\n- 2\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="correspondance"):
        load_yaml_model(path, EvaluationWindows)
    path.write_text("a: !!python/object/apply:os.system ['echo x']\n", encoding="utf-8")
    with pytest.raises(ConfigError):
        load_yaml_model(path, EvaluationWindows)


def test_repository_demo_mandate_examples_are_valid_mandates() -> None:
    for path in sorted((REPO / "config/demo/mandates").glob("*.example.yaml")):
        assert load_yaml_model(path, Mandate).mode is TradingMode.DEMO


# --- Clés publiques -------------------------------------------------------------------------------------------------


def test_public_keys_are_loaded_by_file_name(keys_dir: Path) -> None:
    keys = load_public_keys(keys_dir)
    assert set(keys) == {OWNER_ID}


@pytest.mark.parametrize(
    ("name", "content", "reason"),
    [
        ("owner-2026.pub", base64.b64encode(b"x" * 31).decode(), "32 octets"),
        ("owner-2026.pub", "not base64!!", "illisible"),
        ("intruder-2026.pub", base64.b64encode(b"x" * 32).decode(), "rôle"),
        ("Owner_2026.pub", base64.b64encode(b"x" * 32).decode(), "identifiant"),
    ],
)
def test_malformed_public_keys_are_refused(tmp_path: Path, name: str, content: str, reason: str) -> None:
    (tmp_path / name).write_text(content, encoding="ascii")
    with pytest.raises(ConfigError, match=reason):
        load_public_keys(tmp_path)


def test_empty_key_directory_is_refused(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="aucune clé"):
        load_public_keys(tmp_path)


# --- Documents signés -----------------------------------------------------------------------------------------------


def sealed(
    doc: Mandate | GlobalLossBudget | RearmDocument | RealUnlockDocument, signer: Ed25519PrivateKey = OWNER
) -> str:
    return seal(doc, signer, OWNER_ID, NOW - timedelta(hours=1)).model_dump_json()


def test_signed_demo_mandate_is_accepted(keys_dir: Path, tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    path.write_text(sealed(mandate()), encoding="utf-8")
    verified = verify_document(load_envelope(path), Mandate, load_public_keys(keys_dir), now=NOW)
    assert verified.document.mandate_id == "m1-demo" and verified.key_id == OWNER_ID


def test_unsigned_tampered_or_foreign_mandate_prevents_start(keys_dir: Path, tmp_path: Path) -> None:
    keys = load_public_keys(keys_dir)
    path = tmp_path / "m.json"
    path.write_text(mandate().model_dump_json(), encoding="utf-8")  # non signé
    with pytest.raises(ConfigError):
        load_envelope(path)
    envelope = json.loads(sealed(mandate()))
    envelope["payload"]["limits"]["risk_per_trade"] = "0.05"  # altéré
    path.write_text(json.dumps(envelope), encoding="utf-8")
    with pytest.raises(SignatureError):
        verify_document(load_envelope(path), Mandate, keys, now=NOW)
    path.write_text(sealed(mandate(), signer=Ed25519PrivateKey.generate()), encoding="utf-8")  # clé inconnue
    with pytest.raises(SignatureError):
        verify_document(load_envelope(path), Mandate, keys, now=NOW)


def test_expired_mandate_is_refused(keys_dir: Path, tmp_path: Path) -> None:
    keys = load_public_keys(keys_dir)
    path = tmp_path / "m.json"
    path.write_text(sealed(mandate(valid_from=NOW - timedelta(days=30), valid_until=NOW)), encoding="utf-8")
    with pytest.raises(DocumentRefusedError, match="expiré"):
        verify_document(load_envelope(path), Mandate, keys, now=NOW)


def test_demo_mandate_cannot_name_a_non_demo_account(keys_dir: Path, tmp_path: Path) -> None:
    path = tmp_path / "m.json"
    path.write_text(sealed(mandate(account_refs=("xm-live-a",))), encoding="utf-8")
    with pytest.raises(DocumentRefusedError, match="démo"):
        verify_document(load_envelope(path), Mandate, load_public_keys(keys_dir), now=NOW)


def test_real_documents_are_always_refused_while_real_mode_is_locked(keys_dir: Path, tmp_path: Path) -> None:
    keys = load_public_keys(keys_dir)
    unlock = RealUnlockDocument(
        document_id=uuid4(),
        issued_at=NOW - timedelta(hours=2),
        account_ref="xm-real-test",
        expected_login=12345678,
        expected_server="XMGlobal-Real 1",
        valid_from=NOW - timedelta(hours=1),
        valid_until=NOW + timedelta(days=1),
        mandate_id="m1-real",
        mandate_version=1,
        acknowledgement=(
            "Je déverrouille moi-même le trading réel sur ce compte, à mes risques, dans la fenêtre indiquée."
        ),
    )
    path = tmp_path / "u.json"
    path.write_text(sealed(unlock), encoding="utf-8")
    with pytest.raises(RealTradingLockedError):
        verify_document(load_envelope(path), RealUnlockDocument, keys, now=NOW)


def test_rearm_document_is_only_valid_inside_its_window(keys_dir: Path, tmp_path: Path) -> None:
    keys = load_public_keys(keys_dir)
    rearm = RearmDocument(
        document_id=uuid4(),
        issued_at=NOW - timedelta(hours=1),
        valid_until=NOW + timedelta(hours=1),
        account_refs=("xm-demo-a",),
        lock_command_id=uuid4(),
        lock_level=KillSwitchLevel.CLOSE_ALL_AND_LOCK,
        reason="test",
    )
    path = tmp_path / "r.json"
    path.write_text(sealed(rearm), encoding="utf-8")
    envelope = load_envelope(path)
    verify_document(envelope, RearmDocument, keys, now=NOW)
    with pytest.raises(DocumentRefusedError, match="expiré"):
        verify_document(envelope, RearmDocument, keys, now=NOW + timedelta(hours=2))
    with pytest.raises(DocumentRefusedError, match="pas encore"):
        verify_document(envelope, RearmDocument, keys, now=NOW - timedelta(hours=2))


def test_global_loss_budget_envelope_is_verified(keys_dir: Path, tmp_path: Path) -> None:
    budget = GlobalLossBudget(
        budget_id="owner-real", version=1, issued_at=NOW - timedelta(days=1), valid_from=NOW, total_usd=100
    )
    path = tmp_path / "b.json"
    path.write_text(sealed(budget), encoding="utf-8")
    verified = verify_document(load_envelope(path), GlobalLossBudget, load_public_keys(keys_dir), now=NOW)
    assert verified.document.total_usd == 100
