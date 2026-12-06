"""Points de contrôle externes signés (ADR 0033) : authenticité, non-recul, indépendance du dépôt, détection d'une
restauration simultanée du journal et de son ancre."""

from __future__ import annotations

import base64
import shutil
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from traderia.storage.chained_log import ChainedLog, Checkpoint
from traderia.storage.checkpoints import (
    CheckpointError,
    CheckpointMismatchError,
    CheckpointSignatureError,
    DirectoryCheckpointSink,
    SignedCheckpoint,
    load_checkpoint_public_keys,
    private_key_from_secret,
    private_key_to_secret,
    public_key_text,
    sign_checkpoint,
    verify_against_sinks,
    verify_checkpoint_signature,
)

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
KEY = Ed25519PrivateKey.generate()
KEY_ID = "ckpt-test"
PUBLIC = {KEY_ID: KEY.public_key()}


def fill(log: ChainedLog, start: int, count: int) -> None:
    for i in range(start, start + count):
        log.append(partial(lambda i, _records: {"n": i}, i))


def signed_head(log: ChainedLog, stream: str = "audit:test") -> SignedCheckpoint:
    head = log.checkpoint()
    assert head is not None
    return sign_checkpoint(head, stream=stream, taken_at=NOW, key=KEY, key_id=KEY_ID)


def test_signature_round_trip_and_text_form() -> None:
    signed = sign_checkpoint(Checkpoint(4, "a" * 64), stream="audit:test", taken_at=NOW, key=KEY, key_id=KEY_ID)
    again = SignedCheckpoint.from_json(signed.to_json())
    assert again == signed
    assert verify_checkpoint_signature(again, PUBLIC) == Checkpoint(4, "a" * 64)


@pytest.mark.parametrize("field", ["stream", "seq", "hash", "taken_at", "key_id"])
def test_any_altered_field_breaks_the_signature(field: str) -> None:
    data: dict[str, Any] = sign_checkpoint(
        Checkpoint(4, "a" * 64), stream="audit:test", taken_at=NOW, key=KEY, key_id=KEY_ID
    ).to_dict()
    altered = {
        "stream": "audit:other",
        "seq": 5,
        "hash": "b" * 64,
        "taken_at": (NOW + timedelta(seconds=1)).isoformat(),
        "key_id": "ckpt-other",
    }[field]
    data[field] = altered
    keys = {**PUBLIC, "ckpt-other": KEY.public_key()}
    with pytest.raises(CheckpointSignatureError):
        verify_checkpoint_signature(SignedCheckpoint.from_dict(data), keys)


def test_unknown_key_foreign_signer_and_wrong_role_are_refused() -> None:
    signed = sign_checkpoint(Checkpoint(0, "a" * 64), stream="audit:test", taken_at=NOW, key=KEY, key_id=KEY_ID)
    with pytest.raises(CheckpointSignatureError):
        verify_checkpoint_signature(signed, {})
    with pytest.raises(CheckpointSignatureError):
        verify_checkpoint_signature(signed, {KEY_ID: Ed25519PrivateKey.generate().public_key()})
    with pytest.raises(CheckpointError):
        sign_checkpoint(Checkpoint(0, "a" * 64), stream="audit:test", taken_at=NOW, key=KEY, key_id="owner-2026")
    with pytest.raises(CheckpointError):
        sign_checkpoint(Checkpoint(0, "a" * 64), stream="audit:test", taken_at=NOW.replace(tzinfo=None), key=KEY,
                        key_id=KEY_ID)  # fmt: skip


def test_malformed_checkpoints_are_refused() -> None:
    good = sign_checkpoint(Checkpoint(0, "a" * 64), stream="audit:test", taken_at=NOW, key=KEY, key_id=KEY_ID)
    for bad in (
        {**good.to_dict(), "extra": 1},
        {k: v for k, v in good.to_dict().items() if k != "signature"},
        {**good.to_dict(), "hash": "xyz"},
        {**good.to_dict(), "taken_at": "2026-12-07T09:00:00"},
        {**good.to_dict(), "stream": "Bad Stream"},
    ):
        with pytest.raises(CheckpointError):
            SignedCheckpoint.from_dict(bad)
    for text in ("not json", "[1, 2]"):
        with pytest.raises(CheckpointError):
            SignedCheckpoint.from_json(text)


def test_sink_must_be_independent_of_the_controlled_storage(tmp_path: Path) -> None:
    controlled = tmp_path / "state"
    for overlapping in (controlled, controlled / "checkpoints", tmp_path):
        with pytest.raises(CheckpointError, match="indépendant"):
            DirectoryCheckpointSink(overlapping, controlled=[controlled])
    DirectoryCheckpointSink(tmp_path / "offsite", controlled=[controlled])


def test_simultaneous_restoration_of_log_and_anchor_is_detected(tmp_path: Path) -> None:
    state = tmp_path / "state"
    log = ChainedLog(state / "audit.jsonl")
    fill(log, 0, 3)
    snapshot = tmp_path / "snapshot"
    shutil.copytree(state, snapshot)  # copie complète du journal ET de son ancre
    fill(log, 3, 3)
    sink = DirectoryCheckpointSink(tmp_path / "offsite", controlled=[state])
    sink.publish(signed_head(log))
    assert verify_against_sinks(log.read(), stream="audit:test", sinks=[sink], public_keys=PUBLIC)

    shutil.rmtree(state)
    shutil.copytree(snapshot, state)  # retour à l'état antérieur : la chaîne et l'ancre locales sont cohérentes
    restored = ChainedLog(state / "audit.jsonl").read()
    assert len(restored) == 3
    with pytest.raises(CheckpointMismatchError, match="plus court"):
        verify_against_sinks(restored, stream="audit:test", sinks=[sink], public_keys=PUBLIC)


def test_consistent_rewrite_is_detected(tmp_path: Path) -> None:
    state = tmp_path / "state"
    log = ChainedLog(state / "audit.jsonl")
    fill(log, 0, 4)
    sink = DirectoryCheckpointSink(tmp_path / "offsite", controlled=[state])
    sink.publish(signed_head(log))
    shutil.rmtree(state)
    rewritten = ChainedLog(state / "audit.jsonl")
    fill(rewritten, 100, 4)  # même longueur, contenu différent, chaîne et ancre cohérentes
    with pytest.raises(CheckpointMismatchError, match="réécrit"):
        verify_against_sinks(rewritten.read(), stream="audit:test", sinks=[sink], public_keys=PUBLIC)


def test_published_checkpoints_never_move_backwards(tmp_path: Path) -> None:
    sink = DirectoryCheckpointSink(tmp_path / "offsite", controlled=[tmp_path / "state"])
    sink.publish(sign_checkpoint(Checkpoint(5, "a" * 64), stream="audit:test", taken_at=NOW, key=KEY, key_id=KEY_ID))
    sink.publish(sign_checkpoint(Checkpoint(5, "a" * 64), stream="audit:test", taken_at=NOW, key=KEY, key_id=KEY_ID))
    for seq, digest in ((4, "a" * 64), (5, "b" * 64)):
        with pytest.raises(CheckpointMismatchError, match="recul"):
            sink.publish(
                sign_checkpoint(Checkpoint(seq, digest), stream="audit:test", taken_at=NOW, key=KEY, key_id=KEY_ID)
            )
    latest = sink.latest("audit:test")
    assert latest is not None and latest.seq == 5
    assert sink.latest("audit:other") is None


def test_forged_or_tampered_sink_content_is_refused(tmp_path: Path) -> None:
    state = tmp_path / "state"
    log = ChainedLog(state / "audit.jsonl")
    fill(log, 0, 2)
    sink = DirectoryCheckpointSink(tmp_path / "offsite", controlled=[state])
    forger = Ed25519PrivateKey.generate()
    head = log.checkpoint()
    assert head is not None
    sink.publish(sign_checkpoint(head, stream="audit:test", taken_at=NOW, key=forger, key_id=KEY_ID))
    with pytest.raises(CheckpointSignatureError):
        verify_against_sinks(log.read(), stream="audit:test", sinks=[sink], public_keys=PUBLIC)

    other = DirectoryCheckpointSink(tmp_path / "offsite2", controlled=[state])
    other.publish(signed_head(log))
    path = tmp_path / "offsite2" / "audit__test.checkpoints.jsonl"
    content = path.read_text(encoding="utf-8")
    head_hash = signed_head(log).hash
    assert head_hash in content
    path.write_text(content.replace(head_hash, "0" * 64), encoding="utf-8")  # modifié sans recalculer la chaîne
    with pytest.raises(CheckpointError, match="altéré"):
        other.latest("audit:test")


def test_empty_sink_and_other_stream_checkpoint(tmp_path: Path) -> None:
    log = ChainedLog(tmp_path / "state" / "audit.jsonl")
    fill(log, 0, 1)
    sink = DirectoryCheckpointSink(tmp_path / "offsite", controlled=[tmp_path / "state"])
    assert verify_against_sinks(log.read(), stream="audit:test", sinks=[sink], public_keys=PUBLIC) == []

    class Liar:
        name = "liar"

        def publish(self, signed: SignedCheckpoint) -> None:  # pragma: no cover - jamais appelé
            raise AssertionError

        def latest(self, stream: str) -> SignedCheckpoint | None:
            return signed_head(log, stream="audit:other")

    with pytest.raises(CheckpointError, match="autre flux"):
        verify_against_sinks(log.read(), stream="audit:test", sinks=[Liar()], public_keys=PUBLIC)


def test_key_material_helpers(tmp_path: Path) -> None:
    assert private_key_from_secret(private_key_to_secret(KEY)).public_key() == KEY.public_key()
    with pytest.raises(CheckpointError):
        private_key_from_secret("not base64!")
    keys_dir = tmp_path / "keys"
    keys_dir.mkdir()
    (keys_dir / f"{KEY_ID}.pub").write_text(public_key_text(KEY), encoding="ascii")
    assert set(load_checkpoint_public_keys(keys_dir)) == {KEY_ID}
    (keys_dir / "owner-2026.pub").write_text(public_key_text(KEY), encoding="ascii")
    with pytest.raises(CheckpointError, match="ckpt"):
        load_checkpoint_public_keys(keys_dir)
    (keys_dir / "owner-2026.pub").unlink()
    (keys_dir / "ckpt-bad.pub").write_text(base64.b64encode(b"short").decode(), encoding="ascii")
    with pytest.raises(CheckpointError, match="illisible"):
        load_checkpoint_public_keys(keys_dir)
