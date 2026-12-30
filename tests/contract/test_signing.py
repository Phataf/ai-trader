"""Signatures (ADR 0023) : forme canonique, HMAC avec identifiant de clé, enveloppe Ed25519."""

from __future__ import annotations

import base64
import unicodedata
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import cast
from uuid import UUID

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from tests.factories import HMAC_KEY, HMAC_KEY_ID, NOW, certificate, command, management, mandate
from traderia.core import signing
from traderia.core.contracts import (
    KillSwitchLevel,
    Mandate,
    QualificationCertificate,
    RearmDocument,
    RiskLimits,
    SignedEnvelope,
)
from traderia.core.signing import (
    CanonicalizationError,
    SignatureError,
    canonical_json,
    canonical_value,
    hmac_sign,
    hmac_verify,
    open_envelope,
    seal,
)

OWNER_KEY = Ed25519PrivateKey.generate()
OTHER_KEY = Ed25519PrivateKey.generate()
KEYS = {"owner-2026": OWNER_KEY.public_key()}

# --- forme canonique -----------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (Decimal("0.020"), "0.02"),
        (Decimal("0.02"), "0.02"),
        (Decimal("1E+2"), "100"),
        (Decimal("100.000"), "100"),
        (Decimal("-0.0"), "0"),
        (Decimal("0E-8"), "0"),
        (Decimal("-1.50"), "-1.5"),
    ],
)
def test_equal_decimals_have_one_canonical_form(value: Decimal, expected: str) -> None:
    assert canonical_value(value) == expected


@given(st.decimals(allow_nan=False, allow_infinity=False, places=8))
def test_decimal_canonical_form_is_value_preserving(value: Decimal) -> None:
    text = canonical_value(value)
    assert isinstance(text, str) and "E" not in text and "e" not in text
    assert Decimal(text) == value


def test_equal_models_sign_the_same_bytes() -> None:
    a = RiskLimits(risk_per_trade=Decimal("0.02"))
    b = RiskLimits(risk_per_trade=Decimal("0.020"))
    assert a == b and canonical_json(a) == canonical_json(b)


def test_datetimes_are_normalized_to_utc() -> None:
    assert canonical_value(datetime(2026, 12, 7, 14, 35, tzinfo=UTC)) == "2026-12-07T14:35:00.000000Z"
    with pytest.raises(CanonicalizationError):
        canonical_value(datetime(2026, 12, 7, 14, 35))  # noqa: DTZ001 (volontairement sans fuseau)


@pytest.mark.parametrize("bad", [1.5, b"raw", {1, 2}, Decimal("NaN"), {1: "x"}, timedelta(seconds=1)])
def test_values_without_canonical_form_are_refused(bad: object) -> None:
    with pytest.raises(CanonicalizationError):
        canonical_json(bad)


def test_uuid_and_unicode_are_normalized() -> None:
    assert canonical_value(UUID("0190c8e0-0000-7000-8000-000000000000")) == "0190c8e0-0000-7000-8000-000000000000"
    assert canonical_value("é") == "é"


# --- HMAC ----------------------------------------------------------------------------------------------------


def test_command_hmac_roundtrip_and_tamper_detection() -> None:
    signed = hmac_sign(command(), HMAC_KEY)
    hmac_verify(signed, {HMAC_KEY_ID: HMAC_KEY})
    with pytest.raises(SignatureError):
        hmac_verify(signed.model_copy(update={"volume_lots": Decimal("1.00")}), {HMAC_KEY_ID: HMAC_KEY})
    with pytest.raises(SignatureError, match="absente"):
        hmac_verify(command(), {HMAC_KEY_ID: HMAC_KEY})
    with pytest.raises(SignatureError, match="courte"):
        hmac_sign(command(), b"short")


def test_hmac_rotation_accepts_only_listed_keys() -> None:
    signed = hmac_sign(command(), HMAC_KEY)
    new_key = b"n" * 32
    hmac_verify(signed, {"order-hmac-2027-01": new_key, HMAC_KEY_ID: HMAC_KEY})  # recouvrement
    with pytest.raises(SignatureError, match="inconnue ou retirée"):
        hmac_verify(signed, {"order-hmac-2027-01": new_key})
    with pytest.raises(SignatureError, match="invalide"):
        hmac_verify(signed, {HMAC_KEY_ID: new_key})


def test_hmac_signature_is_bound_to_the_document_type() -> None:
    """Même clé, mêmes octets de corps impossibles à confondre : le type entre dans les données signées."""
    order = hmac_sign(command(), HMAC_KEY)
    manage = hmac_sign(management(), HMAC_KEY)
    assert order.signature != manage.signature
    forged = management(signature=order.signature)
    with pytest.raises(SignatureError):
        hmac_verify(forged, {HMAC_KEY_ID: HMAC_KEY})


def test_hmac_ignores_equivalent_decimal_spellings() -> None:
    signed = hmac_sign(command(volume_lots=Decimal("0.010")), HMAC_KEY)
    hmac_verify(command(**{**signed.model_dump(), "volume_lots": Decimal("0.01")}), {HMAC_KEY_ID: HMAC_KEY})


# --- enveloppe Ed25519 ---------------------------------------------------------------------------------------


def test_mandate_envelope_roundtrip() -> None:
    env = seal(mandate(), OWNER_KEY, "owner-2026", NOW)
    verified = open_envelope(env, Mandate, KEYS)
    assert verified.document == mandate()
    assert verified.key_id == "owner-2026" and len(verified.envelope_sha256) == 64


def test_envelope_detects_tampering_of_payload_and_header() -> None:
    env = seal(mandate(), OWNER_KEY, "owner-2026", NOW)
    payload = dict(env.payload)
    payload["version"] = 2
    with pytest.raises(SignatureError, match="invalide"):
        open_envelope(env.model_copy(update={"payload": payload}), Mandate, KEYS)
    with pytest.raises(SignatureError, match="invalide"):
        open_envelope(env.model_copy(update={"signed_at": NOW + timedelta(days=1)}), Mandate, KEYS)


def test_envelope_refuses_unknown_key_wrong_type_and_obsolete_version() -> None:
    env = seal(mandate(), OWNER_KEY, "owner-2026", NOW)
    with pytest.raises(SignatureError, match="inconnue"):
        open_envelope(env, Mandate, {"other-key": OWNER_KEY.public_key()})
    with pytest.raises(SignatureError, match="type"):
        open_envelope(env, QualificationCertificate, KEYS)
    for version in (1, 3):  # le mandat courant est en version 2 (ADR 0051) : une plus ancienne, une inconnue
        with pytest.raises(SignatureError, match="version"):
            open_envelope(env.model_copy(update={"doc_version": version}), Mandate, KEYS)
    forged = seal(mandate(), OTHER_KEY, "owner-2026", NOW)
    with pytest.raises(SignatureError, match="invalide"):
        open_envelope(forged, Mandate, KEYS)


def test_signature_is_checked_before_the_content_is_interpreted() -> None:
    """Une charge invalide mais mal signée est refusée pour sa signature, pas analysée."""
    env = seal(mandate(), OWNER_KEY, "owner-2026", NOW)
    with pytest.raises(SignatureError, match="invalide"):
        open_envelope(env.model_copy(update={"payload": {"evil": True}}), Mandate, KEYS)


def test_non_canonical_payload_is_refused_even_if_signed() -> None:
    env = seal(mandate(), OWNER_KEY, "owner-2026", NOW)
    payload = dict(env.payload)
    limits = dict(payload["limits"])  # type: ignore[arg-type]
    limits["risk_per_trade"] = "0.020"
    payload["limits"] = limits
    resigned = _resign(env, payload)
    with pytest.raises(SignatureError, match="non canonique"):
        open_envelope(resigned, Mandate, KEYS)


def test_signed_but_invalid_document_is_refused() -> None:
    env = seal(mandate(), OWNER_KEY, "owner-2026", NOW)
    payload = dict(env.payload)
    payload["valid_until"] = payload["valid_from"]
    with pytest.raises(SignatureError, match="non conforme"):
        open_envelope(_resign(env, payload), Mandate, KEYS)


def test_certificate_envelope_uses_the_gate_key() -> None:
    gate = Ed25519PrivateKey.generate()
    env = seal(certificate(), gate, "gate-2026", NOW)
    assert open_envelope(env, QualificationCertificate, {"gate-2026": gate.public_key()}).document.decision == "PASSED"
    with pytest.raises(SignatureError):
        open_envelope(env, QualificationCertificate, KEYS)


def _resign(env: SignedEnvelope, payload: Mapping[str, object]) -> SignedEnvelope:
    """Re-signe une charge arbitraire avec la clé du propriétaire (simule un outil de signature défaillant)."""
    fields: dict[str, object] = {**env.model_dump(mode="python"), "payload": payload}
    raw = OWNER_KEY.sign(signing._envelope_input(fields))
    return SignedEnvelope.model_validate({**fields, "signature": base64.b64encode(raw).decode("ascii")})


# --- séparation des signataires et charge canonique ------------------------------------------------------------


def test_gate_key_cannot_sign_a_mandate_nor_owner_key_a_certificate() -> None:
    gate = Ed25519PrivateKey.generate()
    mixed = {"owner-2026": OWNER_KEY.public_key(), "gate-2026": gate.public_key()}
    with pytest.raises(ValidationError, match="owner-"):
        seal(mandate(), gate, "gate-2026", NOW)
    with pytest.raises(ValidationError, match="gate-"):
        seal(certificate(), OWNER_KEY, "owner-2026", NOW)
    assert open_envelope(seal(mandate(), OWNER_KEY, "owner-2026", NOW), Mandate, mixed).key_id == "owner-2026"


def test_equivalent_unicode_spelling_cannot_be_swapped_inside_a_signed_payload() -> None:
    doc = RearmDocument(
        document_id=UUID("0190c8e0-0000-7000-8000-000000000001"),
        issued_at=NOW,
        valid_until=NOW + timedelta(hours=2),
        account_refs=("xm-demo-a",),
        lock_command_id=UUID("0190c8e0-0000-7000-8000-000000000002"),
        lock_level=KillSwitchLevel.CLOSE_ALL_AND_LOCK,
        reason="réarmement après vérification",
    )
    env = seal(doc, OWNER_KEY, "owner-2026", NOW)
    assert open_envelope(env, RearmDocument, KEYS).document.reason == doc.reason
    decomposed = unicodedata.normalize("NFD", doc.reason)
    swapped = env.model_copy(update={"payload": {**env.payload, "reason": decomposed}})
    with pytest.raises(SignatureError, match="non canonique"):
        open_envelope(swapped, RearmDocument, KEYS)


def test_float_injected_in_a_signed_payload_is_refused() -> None:
    env = seal(mandate(), OWNER_KEY, "owner-2026", NOW)
    limits = {**cast(dict[str, object], env.payload["limits"]), "risk_per_trade": 0.02}
    tampered = env.model_copy(update={"payload": {**env.payload, "limits": limits}})
    with pytest.raises(SignatureError):
        open_envelope(tampered, Mandate, KEYS)
