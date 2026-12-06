"""Audit chaîné local (jalon 1.1, étape 7 ; AC1-03, AC1-07, ADR 0018 et 0023)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from tests.factories import NOW
from tests.pg_support import Streams
from traderia.core.ports import FixedClock, SecretValue
from traderia.core.signing import chain_hash
from traderia.observability.logging import SecretScrubber
from traderia.storage.audit import GENESIS, AuditLog, verify_audit
from traderia.storage.chained_log import ChainedStream, ChainIntegrityError

FAKE_SECRET = "fake-secret-" + "q7" * 12  # valeur factice injectée (AC1-03)


def audit(path: Path | ChainedStream, scrubber: SecretScrubber | None = None) -> AuditLog:
    return AuditLog(path, FixedClock(NOW), actor="control", scrubber=scrubber)


def test_events_are_chained_with_the_frozen_contract_hash(streams: Streams) -> None:
    log = audit(streams("audit"))
    first = log.record("CONFIG", "mandate.registered", subject_id="m1-demo", payload={"version": 1})
    second = log.record("SECURITY", "vault.secret_set", payload={"name": "hmac.order-hmac-2026-12"})
    assert first.seq == 0 and first.prev_hash == GENESIS and first.hash == chain_hash(first)
    assert second.prev_hash == first.hash and second.hash == chain_hash(second)
    report = verify_audit(streams("audit"))
    assert report.events == 2 and report.head_hash == second.hash


def test_chain_continues_after_restart(streams: Streams) -> None:
    path = streams("audit")
    audit(path).record("SYSTEM", "service.started")
    event = audit(path).record("SYSTEM", "service.started")
    assert event.seq == 1
    assert verify_audit(path).events == 2


@pytest.mark.parametrize("tamper", ["modify_payload", "delete", "insert_foreign", "reorder"])
def test_verification_detects_modified_deleted_or_inserted_lines(tmp_path: Path, tamper: str) -> None:
    path = tmp_path / "audit.jsonl"
    log = audit(path)
    for i in range(4):
        log.record("RISK", "intent.refused", payload={"i": i})
    content = path.read_text(encoding="utf-8").splitlines(keepends=True)
    if tamper == "modify_payload":
        record = json.loads(content[1])
        record["body"]["payload"]["i"] = 42
        content[1] = json.dumps(record) + "\n"
    elif tamper == "delete":
        del content[2]
    elif tamper == "insert_foreign":
        other = tmp_path / "other.jsonl"
        audit(other).record("RISK", "intent.refused", payload={"i": 9})
        content.insert(2, other.read_text(encoding="utf-8"))
    elif tamper == "reorder":
        content[1], content[2] = content[2], content[1]
    path.write_text("".join(content), encoding="utf-8")
    with pytest.raises(ChainIntegrityError):
        verify_audit(path)


def test_event_level_chain_is_checked_even_if_transport_chain_is_rebuilt(tmp_path: Path) -> None:
    """Quelqu'un qui recalcule la chaîne de transport sans recalculer celle des événements est détecté."""
    from traderia.storage.chained_log import record_hash  # noqa: PLC0415

    path = tmp_path / "audit.jsonl"
    log = audit(path)
    for i in range(3):
        log.record("RISK", "intent.refused", payload={"i": i})
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    records[1]["body"]["payload"]["i"] = 7
    prev = records[0]["hash"]
    for record in records[1:]:
        record["prev"] = prev
        record["hash"] = record_hash(record["seq"], prev, record["body"])
        prev = record["hash"]
    path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    path.with_name(path.name + ".head").write_text(json.dumps({"seq": 2, "hash": prev}), encoding="ascii")
    with pytest.raises(ChainIntegrityError, match="événement"):
        verify_audit(path)


def test_injected_fake_secret_never_reaches_the_audit(tmp_path: Path) -> None:
    scrubber = SecretScrubber()
    scrubber.register(SecretValue(FAKE_SECRET))
    path = tmp_path / "audit.jsonl"
    log = audit(path, scrubber)
    log.record("SECURITY", "vault.secret_set", payload={"token": FAKE_SECRET, "note": f"value={FAKE_SECRET}"})
    log.record("SECURITY", "vault.secret_set", payload={"value": SecretValue(FAKE_SECRET)})
    assert FAKE_SECRET not in path.read_text(encoding="utf-8")
    assert verify_audit(path).events == 2


def test_clock_is_injected(streams: Streams) -> None:
    clock = FixedClock(NOW)
    log = AuditLog(streams("audit"), clock, actor="control")
    clock.advance(timedelta(minutes=5).total_seconds())
    assert log.record("SYSTEM", "tick").occurred_at == NOW + timedelta(minutes=5)


def _snapshot(path: Path) -> dict[Path, bytes]:
    head = path.with_name(path.name + ".head")
    return {p: p.read_bytes() for p in (path, head)}


def test_restored_older_state_passes_local_checks_but_not_an_external_checkpoint(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = audit(path)
    log.record("RISK", "intent.refused", payload={"i": 0})
    old = _snapshot(path)  # copie complète, cohérente, d'un état antérieur
    log.record("KILL_SWITCH", "kill_switch.engaged")
    checkpoint = verify_audit(path).head  # noté hors du poste
    assert checkpoint is not None
    for file, content in old.items():
        file.write_bytes(content)  # restauration du journal ET de l'ancre
    assert verify_audit(path).events == 1  # limite assumée : la chaîne locale seule ne le voit pas
    with pytest.raises(ChainIntegrityError, match="point de contrôle"):
        verify_audit(path, checkpoint)


def test_consistent_rewrite_of_log_and_anchor_is_caught_by_the_external_checkpoint(tmp_path: Path) -> None:
    """La réécriture n'exige aucun secret : c'est la limite documentée de la chaîne locale (ADR 0033)."""
    path = tmp_path / "audit.jsonl"
    log = audit(path)
    for i in range(3):
        log.record("RISK", "intent.refused", payload={"i": i})
    checkpoint = verify_audit(path).head
    assert checkpoint is not None
    rebuilt = tmp_path / "rebuilt.jsonl"
    forged = audit(rebuilt)  # réécriture complète et cohérente : événements, chaîne, ancre
    for i in (0, 7, 2):
        forged.record("RISK", "intent.refused", payload={"i": i})
    for suffix in ("", ".head"):
        path.with_name(path.name + suffix).write_bytes(rebuilt.with_name(rebuilt.name + suffix).read_bytes())
    assert verify_audit(path).events == 3  # limite assumée
    with pytest.raises(ChainIntegrityError, match="point de contrôle"):
        verify_audit(path, checkpoint)


def test_checkpoint_text_round_trip_and_refusal() -> None:
    from traderia.storage.chained_log import Checkpoint  # noqa: PLC0415

    checkpoint = Checkpoint(3, "ab" * 32)
    assert Checkpoint.parse(str(checkpoint)) == checkpoint
    for bad in ("3", "x:" + "ab" * 32, "3:" + "zz" * 32, "3:abc"):
        with pytest.raises(ValueError, match="point de contrôle"):
            Checkpoint.parse(bad)
