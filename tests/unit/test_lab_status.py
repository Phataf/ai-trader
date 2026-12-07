"""Lecture vérifiée des statuts sans base (ADR 0036, point 6) : ce que la base empêche déjà doit aussi être détecté
par le lecteur, qui ne la croit pas (texte stocké altéré, journal délié), et une fenêtre échue ne retire rien."""

from __future__ import annotations

import hashlib
from datetime import timedelta
from uuid import UUID, uuid4

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from tests.contract.test_lab_contracts import T0, status_change
from traderia.core.contracts import StrategyStatusDecision, ValidationStatus
from traderia.core.contracts.lab import StrategyStatusChange
from traderia.core.signing import seal
from traderia.lab.registry import verify_status_journal
from traderia.lab.registry.canonical import unsigned_canonical_json
from traderia.lab.registry.status import JournalRow

KEY = Ed25519PrivateKey.generate()
KEYS = {"owner-2026": KEY.public_key()}
SPEC = "a" * 64


def row(change: StrategyStatusChange, seq: int, previous: UUID | None, **owner: object) -> JournalRow:
    return JournalRow(
        change_id=change.change_id,
        seq=seq,
        previous_change_id=previous,
        payload=unsigned_canonical_json(change).decode("utf-8"),
        **owner,  # type: ignore[arg-type]
    )


def journal() -> tuple[list[JournalRow], StrategyStatusChange]:
    born = status_change(from_status=None, to_status="DRAFT", evidence_experiment_ids=())
    candidate = status_change()
    decision = StrategyStatusDecision(
        decision_id=uuid4(),
        issued_at=T0,
        valid_from=T0,
        valid_until=T0 + timedelta(hours=1),
        strategy_id=candidate.strategy_id,
        version=candidate.version,
        strategy_spec_sha256=SPEC,
        previous_change_id=candidate.change_id,
        from_status=ValidationStatus.LAB_CANDIDATE,
        to_status=ValidationStatus.DEMO_ADMITTED,
        reason="admission",
        evidence_experiment_ids=candidate.evidence_experiment_ids,
    )
    admitted = decision.as_status_change(change_id=uuid4(), decided_at=T0)
    text_ = seal(decision, KEY, "owner-2026", T0).model_dump_json()
    owner = {
        "owner_decision_id": decision.decision_id,
        "owner_envelope": text_,
        "owner_envelope_sha256": hashlib.sha256(text_.encode()).hexdigest(),
    }
    rows = [row(born, 1, None), row(candidate, 2, born.change_id), row(admitted, 3, candidate.change_id, **owner)]
    return rows, admitted


def test_a_valid_journal_gives_the_owner_status_even_after_the_window_expired() -> None:
    rows, admitted = journal()
    status = verify_status_journal("xau-orb-london", "1.1.0", rows, SPEC, KEYS)
    assert status.status is ValidationStatus.DEMO_ADMITTED and status.change_id == admitted.change_id
    assert not status.critical  # fenêtre échue depuis longtemps : elle ne bornait que l'enregistrement


def test_an_altered_stored_envelope_is_ignored_and_reported() -> None:
    rows, _ = journal()
    owner_row = rows[2]
    altered = owner_row.owner_envelope.replace("admission", "admissioN") if owner_row.owner_envelope else None
    rows[2] = JournalRow(**{**owner_row.__dict__, "owner_envelope": altered})
    status = verify_status_journal("xau-orb-london", "1.1.0", rows, SPEC, KEYS)
    assert status.status is ValidationStatus.LAB_CANDIDATE and status.critical
    assert "empreinte" in status.anomalies[0].reason


def test_a_wrong_spec_or_an_unlinked_journal_does_not_count() -> None:
    rows, _ = journal()
    assert verify_status_journal("xau-orb-london", "1.1.0", rows, "b" * 64, KEYS).status is (
        ValidationStatus.LAB_CANDIDATE
    )
    unlinked = [rows[0], JournalRow(**{**rows[1].__dict__, "previous_change_id": None}), rows[2]]
    status = verify_status_journal("xau-orb-london", "1.1.0", unlinked, SPEC, KEYS)
    assert status.status is ValidationStatus.DRAFT
    assert [a.reason for a in status.anomalies] == [
        "journal non lié à sa tête",
        "postérieur à un changement non vérifié",
    ]


def test_without_owner_keys_no_owner_row_counts() -> None:
    rows, _ = journal()
    gate_only = {"gate-2026": KEY.public_key()}
    status = verify_status_journal("xau-orb-london", "1.1.0", rows, SPEC, gate_only)
    assert status.status is ValidationStatus.LAB_CANDIDATE and status.critical
