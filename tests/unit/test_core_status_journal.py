"""Vérification des statuts dans le noyau (ADR 0036, point 9 ; jalon 1.6, incrément 0) : même fonction que celle du
laboratoire, drapeau d'intégrité dégradée, port de lecture satisfait par le registre du laboratoire."""

from __future__ import annotations

import hashlib
import inspect

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import traderia.lab.registry as lab_registry
import traderia.lab.registry.status as lab_status
from tests.unit.test_lab_status import KEYS, SPEC, journal
from traderia.core import status_journal as core
from traderia.core.contracts import SignedEnvelope, ValidationStatus
from traderia.core.ports import StatusJournalPort
from traderia.core.status_journal import JournalRow, verify_status_journal
from traderia.lab.registry.store import PgLabRegistry

pytestmark = pytest.mark.unit


def test_the_lab_reexports_the_core_verification_unchanged() -> None:
    for name in ("JournalRow", "StatusAnomaly", "VerifiedStatus", "owner_keys", "verify_status_journal"):
        assert getattr(lab_status, name) is getattr(core, name)
    assert lab_registry.verify_status_journal is core.verify_status_journal
    assert lab_status.OWNER_KEY_PREFIX == core.OWNER_KEY_PREFIX == "owner-"


def test_a_verified_journal_is_not_degraded() -> None:
    rows, admitted = journal()
    status = verify_status_journal("xau-orb-london", "1.1.0", rows, SPEC, KEYS)
    assert status.status is ValidationStatus.DEMO_ADMITTED and status.change_id == admitted.change_id
    assert not status.degraded and not status.critical


def _with_envelope(row: JournalRow, envelope: SignedEnvelope) -> JournalRow:
    text = envelope.model_dump_json()
    return JournalRow(
        **{**row.__dict__, "owner_envelope": text, "owner_envelope_sha256": hashlib.sha256(text.encode()).hexdigest()}
    )


def test_an_invalid_signature_unknown_key_or_gate_key_degrades_the_status() -> None:
    rows, _ = journal()
    stored = rows[2].owner_envelope
    assert stored is not None
    envelope = SignedEnvelope.model_validate_json(stored)
    other = Ed25519PrivateKey.generate().public_key()
    signature = envelope.signature
    forged = envelope.model_copy(
        update={"signature": signature[:-4] + ("AAAA" if signature[-4:] != "AAAA" else "BBBB")}
    )
    cases = {
        "signature invalide": ([*rows[:2], _with_envelope(rows[2], forged)], KEYS),
        "clé inconnue": (rows, {"owner-other": other}),
        "clé de la porte": (rows, {"gate-2026": next(iter(KEYS.values()))}),
    }
    for label, (journal_rows, keys) in cases.items():
        status = verify_status_journal("xau-orb-london", "1.1.0", journal_rows, SPEC, keys)
        assert status.degraded, label  # aucune nouvelle prise de risque
        assert status.status is ValidationStatus.LAB_CANDIDATE, label  # dernier statut vérifié : informatif
        assert status.anomalies[0].reason, label


def test_the_lab_registry_satisfies_the_status_journal_port() -> None:
    def as_port(registry: PgLabRegistry) -> StatusJournalPort:
        return registry  # vérifié par mypy (structurel)

    assert callable(as_port)
    port = inspect.signature(StatusJournalPort.verified_status)
    lab = inspect.signature(PgLabRegistry.verified_status)
    assert list(port.parameters) == list(lab.parameters)
    assert port.return_annotation == lab.return_annotation == "VerifiedStatus"
