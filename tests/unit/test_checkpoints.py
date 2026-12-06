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
    FreshnessPolicy,
    SignedCheckpoint,
    assess_freshness,
    ensure_distinct_keys,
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
        offsite = False

        def streams(self) -> list[str]:  # pragma: no cover - jamais appelé
            raise AssertionError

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


# --- fraîcheur et indépendance (décision du propriétaire du 2026-12-06) -----------------------------------------------

POLICY = FreshnessPolicy(max_age_hours=26, min_offsite_sinks=1)


def offsite_sink(tmp_path: Path, name: str = "offsite") -> DirectoryCheckpointSink:
    return DirectoryCheckpointSink(tmp_path / name, controlled=[tmp_path / "state"], offsite=True)


def publish_at(sink: DirectoryCheckpointSink, log: ChainedLog, at: datetime) -> None:
    head = log.checkpoint()
    assert head is not None
    sink.publish(sign_checkpoint(head, stream="audit:test", taken_at=at, key=KEY, key_id=KEY_ID))


def test_a_valid_signature_is_not_proof_of_freshness(tmp_path: Path) -> None:
    log = ChainedLog(tmp_path / "state" / "audit.jsonl")
    fill(log, 0, 2)
    sink = offsite_sink(tmp_path)
    publish_at(sink, log, NOW - timedelta(days=3))  # authentique, mais ancien
    assert verify_against_sinks(log.read(), stream="audit:test", sinks=[sink], public_keys=PUBLIC)  # signature valide
    problems = assess_freshness([sink], now=NOW, policy=POLICY, public_keys=PUBLIC)
    assert len(problems) == 1 and "72.0 h" in problems[0]
    publish_at(sink, log, NOW - timedelta(hours=1))
    assert assess_freshness([sink], now=NOW, policy=POLICY, public_keys=PUBLIC) == []


def test_freshness_needs_an_independent_sink(tmp_path: Path) -> None:
    log = ChainedLog(tmp_path / "state" / "audit.jsonl")
    fill(log, 0, 1)
    local = DirectoryCheckpointSink(tmp_path / "local", controlled=[tmp_path / "state"])
    publish_at(local, log, NOW)
    problems = assess_freshness([local], now=NOW, policy=POLICY, public_keys=PUBLIC)
    assert problems and "indépendant" in problems[0]
    empty = offsite_sink(tmp_path, "vide")
    assert any(
        "aucun point de contrôle" in p for p in assess_freshness([empty], now=NOW, policy=POLICY, public_keys=PUBLIC)
    )


def test_future_dated_or_forged_checkpoints_do_not_count(tmp_path: Path) -> None:
    log = ChainedLog(tmp_path / "state" / "audit.jsonl")
    fill(log, 0, 1)
    sink = offsite_sink(tmp_path)
    publish_at(sink, log, NOW + timedelta(hours=2))
    assert "futur" in assess_freshness([sink], now=NOW, policy=POLICY, public_keys=PUBLIC)[0]
    other = offsite_sink(tmp_path, "forge")
    head = log.checkpoint()
    assert head is not None
    forged = sign_checkpoint(head, stream="audit:test", taken_at=NOW, key=Ed25519PrivateKey.generate(), key_id=KEY_ID)
    other.publish(forged)
    problems = assess_freshness([other], now=NOW, policy=POLICY, public_keys=PUBLIC)
    assert any("signature invalide" in p for p in problems) and any("aucun" in p for p in problems)


def test_restoring_the_log_and_a_local_sink_is_caught_by_the_independent_sink(tmp_path: Path) -> None:
    """Attaquant capable de restaurer la base, son journal local et le dépôt local : l'ancien point de contrôle restauré
    est authentique, mais le dépôt indépendant garde le plus récent, et ne recule jamais."""
    state = tmp_path / "state"
    log = ChainedLog(state / "audit.jsonl")
    fill(log, 0, 2)
    local = DirectoryCheckpointSink(tmp_path / "local", controlled=[state])
    offsite = offsite_sink(tmp_path)
    publish_at(local, log, NOW - timedelta(hours=30))
    old_state, old_local = tmp_path / "old-state", tmp_path / "old-local"
    shutil.copytree(state, old_state)
    shutil.copytree(tmp_path / "local", old_local)
    fill(log, 2, 3)  # pertes consommées, verrou de budget, etc.
    for sink in (local, offsite):
        publish_at(sink, log, NOW - timedelta(hours=1))
    shutil.rmtree(state)
    shutil.copytree(old_state, state)  # restauration de la base et de son journal
    shutil.rmtree(tmp_path / "local")
    shutil.copytree(old_local, tmp_path / "local")  # et de l'ancien point de contrôle local, authentique
    restored = ChainedLog(state / "audit.jsonl").read()
    assert verify_against_sinks(restored, stream="audit:test", sinks=[local], public_keys=PUBLIC)  # passe seul
    with pytest.raises(CheckpointMismatchError):
        verify_against_sinks(restored, stream="audit:test", sinks=[local, offsite], public_keys=PUBLIC)
    # Une signature fraîche de l'état restauré, avec la clé du poste, ne fait pas reculer le dépôt indépendant.
    head = ChainedLog(state / "audit.jsonl").checkpoint()
    assert head is not None
    with pytest.raises(CheckpointMismatchError, match="recul"):
        offsite.publish(sign_checkpoint(head, stream="audit:test", taken_at=NOW, key=KEY, key_id=KEY_ID))


def test_sinks_list_their_streams(tmp_path: Path) -> None:
    log = ChainedLog(tmp_path / "state" / "audit.jsonl")
    fill(log, 0, 1)
    sink = offsite_sink(tmp_path)
    head = log.checkpoint()
    assert head is not None
    for stream in ("pg:audit_events:services.audit", "migration:document_registry:control.mandates"):
        sink.publish(sign_checkpoint(head, stream=stream, taken_at=NOW, key=KEY, key_id=KEY_ID))
    assert sink.streams() == ["migration:document_registry:control.mandates", "pg:audit_events:services.audit"]


def test_checkpoint_keys_are_distinct_from_owner_and_gate_keys() -> None:
    owner, gate = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    signers = {"owner-2026": owner.public_key(), "gate-2026": gate.public_key()}
    ensure_distinct_keys(PUBLIC, signers)
    with pytest.raises(CheckpointError, match="owner-2026"):
        ensure_distinct_keys({"ckpt-xy": owner.public_key()}, signers)
    with pytest.raises(CheckpointError, match="gate-2026"):
        ensure_distinct_keys({"ckpt-xy": gate.public_key()}, signers)
    # Domaines de signature distincts : une signature de point de contrôle ne vaut pas pour un document, et
    # inversement (traderia.checkpoint.v1 contre l'enveloppe des documents).
    signed = sign_checkpoint(Checkpoint(0, "a" * 64), stream="audit:test", taken_at=NOW, key=owner, key_id="ckpt-xy")
    with pytest.raises(CheckpointSignatureError):
        verify_checkpoint_signature(signed, {"ckpt-xy": KEY.public_key()})
