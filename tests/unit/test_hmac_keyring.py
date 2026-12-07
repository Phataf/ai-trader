"""Rotation des clés HMAC des commandes (jalon 1.1, étape 3)."""

from __future__ import annotations

import base64

import pytest
from pydantic import ValidationError

from tests.factories import command
from traderia.control.keys import HmacKeyConfig, HmacKeyRing, decode_key, secret_name
from traderia.core.ports import InMemorySecretStore
from traderia.core.signing import SignatureError

OLD, NEW = "order-hmac-2026-12", "order-hmac-2027-01"
K_OLD, K_NEW = b"o" * 32, b"n" * 32


def store() -> InMemorySecretStore:
    return InMemorySecretStore(
        {secret_name(OLD): base64.b64encode(K_OLD).decode(), secret_name(NEW): base64.b64encode(K_NEW).decode()}
    )


def ring(active: str, accepted: tuple[str, ...]) -> HmacKeyRing:
    return HmacKeyRing.from_store(HmacKeyConfig(active_key_id=active, accepted_key_ids=accepted), store())


def test_rotation_with_overlap_then_retirement() -> None:
    signed_old = ring(OLD, (OLD,)).sign(command(key_id=OLD, signature=None))
    overlap = ring(NEW, (NEW, OLD))
    overlap.verify(signed_old)  # recouvrement : l'ancienne clé vérifie encore
    signed_new = overlap.sign(command(key_id=NEW, signature=None))
    retired = ring(NEW, (NEW,))
    retired.verify(signed_new)
    with pytest.raises(SignatureError, match="inconnue ou retirée"):
        retired.verify(signed_old)


def test_only_the_active_key_signs() -> None:
    with pytest.raises(SignatureError, match="clé active"):
        ring(NEW, (NEW, OLD)).sign(command(key_id=OLD, signature=None))


def test_tampered_command_is_refused() -> None:
    r = ring(OLD, (OLD,))
    signed = r.sign(command(key_id=OLD, signature=None))
    # The last comment character is random (base32 of a uuid7): always replace it with a different one.
    replacement = "Y" if signed.comment[-1] == "X" else "X"
    tampered = signed.model_copy(update={"comment": signed.comment[:-1] + replacement})
    assert tampered.comment != signed.comment
    with pytest.raises(SignatureError):
        r.verify(tampered)


def test_config_requires_active_key_among_accepted_ones() -> None:
    with pytest.raises(ValidationError, match="clé active"):
        HmacKeyConfig(active_key_id=NEW, accepted_key_ids=(OLD,))
    with pytest.raises(ValidationError, match="double"):
        HmacKeyConfig(active_key_id=OLD, accepted_key_ids=(OLD, OLD))


def test_short_or_unreadable_keys_are_refused() -> None:
    with pytest.raises(SignatureError, match="trop courte"):
        decode_key(base64.b64encode(b"short").decode())
    with pytest.raises(SignatureError, match="illisible"):
        decode_key("not base64 !!")


def test_ring_refuses_an_active_key_it_does_not_hold() -> None:
    with pytest.raises(SignatureError, match="absente"):
        HmacKeyRing(NEW, {OLD: K_OLD})
    overlap = ring(NEW, (NEW, OLD))
    assert overlap.active_key_id == NEW and set(overlap.accepted_key_ids) == {NEW, OLD}
