"""Autorisations de dépense signées par des clés éphémères, créées dans les tests seulement (ADR 0041, n°7).

Le vérificateur de production lira l'enveloppe signée (N7-3). Celui-ci vérifie une vraie signature Ed25519 sur la forme
canonique du contenu : un octet changé, une autre clé ou un autre identifiant font refuser. Aucune clé n'est écrite sur
disque hors du dossier temporaire d'un test.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Mapping
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pydantic import ValidationError

from traderia.core.contracts.base import ContractModel
from traderia.core.ids import uuid7
from traderia.models_gateway.spend_authorization import (
    SpendAuthorizationPayload,
    SpendRefusedError,
    SpendRevocationPayload,
    VerifiedAuthorization,
    VerifiedRevocation,
)

ISSUED = datetime(2027, 3, 10, 8, 0, tzinfo=UTC)
DEPLOYMENT = UUID("01960000-0000-7000-8000-00000000d3a1")
GATEWAY = "models-gateway"
BASE_ROLE = "tia_models"


def payload(policy_sha256: str = "0" * 64, **over: Any) -> dict[str, Any]:
    """Une autorisation positive de 7 jours, valable en tout point ; ``over`` change un champ."""
    seen = (ISSUED - timedelta(days=2)).date()
    fields: dict[str, Any] = {
        "document_id": "01960000-0000-7000-8000-0000000000a1",
        "issued_at": ISSUED,
        "valid_from": ISSUED,
        "valid_until": ISSUED + timedelta(days=7),
        "daily_usd": Decimal("1"),
        "envelopes": {"traders_daily_usd": "0.40", "lab_daily_usd": "0.40", "common_daily_usd": "0.20"},
        "deployment_id": DEPLOYMENT,
        "policy_sha256": policy_sha256,
        "gateway_ref": GATEWAY,
        "base_role": BASE_ROLE,
        "sequence": 1,
        "provider_caps": [cap("ORGANIZATION", "10", seen), cap("WORKSPACE", "8", seen)],
        "auto_reload_disabled": True,
        "auto_reload_seen_on": seen,
    }
    return fields | over


def cap(level: str, amount: str, seen: date, refusal: date | None = None, period: str = "2027-03") -> dict[str, Any]:
    return {
        "level": level,
        "amount_usd": amount,
        "period": period,
        "seen_on": seen,
        "refusal_seen_on": refusal or seen - timedelta(days=20),
    }


class EphemeralSigner:
    def __init__(self, key_id: str = "aispend-2027-03") -> None:
        self.key_id = key_id
        self.private = Ed25519PrivateKey.generate()

    @property
    def public(self) -> Ed25519PublicKey:
        return self.private.public_key()

    def sign(self, fields: Mapping[str, Any], *, key_id: str | None = None) -> bytes:
        return self._sign(SpendAuthorizationPayload, fields, key_id)

    def sign_revocation(self, fields: Mapping[str, Any], *, key_id: str | None = None) -> bytes:
        return self._sign(SpendRevocationPayload, fields, key_id)

    def _sign(self, model: type[ContractModel], fields: Mapping[str, Any], key_id: str | None) -> bytes:
        content = model.model_validate(fields).model_dump(mode="json")
        canonical = json.dumps(content, sort_keys=True, separators=(",", ":")).encode()
        signature = base64.b64encode(self.private.sign(canonical)).decode()
        envelope = {"key_id": key_id or self.key_id, "payload": content, "signature": signature}
        return json.dumps(envelope).encode()


def revocation(issued_at: datetime, **target: Any) -> dict[str, Any]:
    """Révocation d'un document (``revoked_document_id``) ou d'une clé (``revoked_key_id``)."""
    return {"document_id": uuid7(), "issued_at": issued_at, "reason": "essai"} | target


class EphemeralVerifier:
    """Vérifie la signature avec les clés publiques données, puis le contenu."""

    def __init__(self, keys: Mapping[str, Ed25519PublicKey]) -> None:
        self._keys = dict(keys)

    def verify(self, raw: bytes) -> VerifiedAuthorization:
        key_id, content = self._open(raw)
        try:
            return VerifiedAuthorization(key_id=key_id, payload=SpendAuthorizationPayload.model_validate(content))
        except ValidationError:
            raise SpendRefusedError("autorisation non valable") from None

    def verify_revocation(self, raw: bytes) -> VerifiedRevocation:
        key_id, content = self._open(raw)
        try:
            return VerifiedRevocation(key_id=key_id, payload=SpendRevocationPayload.model_validate(content))
        except ValidationError:
            raise SpendRefusedError("révocation non valable") from None

    def _open(self, raw: bytes) -> tuple[str, Any]:
        try:
            envelope = json.loads(raw)
            key = self._keys[envelope["key_id"]]
            content = envelope["payload"]
            canonical = json.dumps(content, sort_keys=True, separators=(",", ":")).encode()
            key.verify(base64.b64decode(envelope["signature"]), canonical)
        except (ValueError, KeyError, TypeError, InvalidSignature):
            raise SpendRefusedError("document non signé ou illisible") from None
        return str(envelope["key_id"]), content
