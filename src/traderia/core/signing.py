"""Signatures : JSON canonique, HMAC-SHA256 pour les commandes internes, Ed25519 pour les documents du
propriétaire (mandats) et de la porte statistique (certificats).

Les clés viennent du coffre-fort (HMAC, clé privée de la porte) ou du dossier des clés publiques. Aucune fonction
de ce module ne journalise une clé ni un contenu signé.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from .contracts.base import ContractModel

SIGNATURE_FIELD = "signature"


class SignatureError(Exception):
    """Signature absente, invalide ou d'une clé inattendue."""


def canonical_bytes(model: ContractModel, exclude: frozenset[str] = frozenset({SIGNATURE_FIELD})) -> bytes:
    """JSON canonique : clés triées, sans espaces, UTF-8 ; décimaux et dates sous leur forme JSON Pydantic."""
    data = model.model_dump(mode="json", exclude=set(exclude))
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# --- HMAC (commandes internes : service de contrôle -> passerelle) -------------------------------------------


def hmac_sign[M: ContractModel](model: M, key: bytes) -> M:
    if len(key) < 32:
        raise SignatureError("clé HMAC trop courte (32 octets minimum)")
    digest = hmac.new(key, canonical_bytes(model), hashlib.sha256).hexdigest()
    return model.model_copy(update={SIGNATURE_FIELD: digest})


def hmac_verify(model: ContractModel, key: bytes) -> None:
    sig = getattr(model, SIGNATURE_FIELD, None)
    if not sig:
        raise SignatureError("signature absente")
    expected = hmac.new(key, canonical_bytes(model), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        raise SignatureError("signature HMAC invalide")


# --- Ed25519 (mandats du propriétaire, certificats de la porte) -----------------------------------------------


def ed25519_sign[M: ContractModel](model: M, private_key: Ed25519PrivateKey) -> M:
    sig = private_key.sign(canonical_bytes(model))
    return model.model_copy(update={SIGNATURE_FIELD: base64.b64encode(sig).decode("ascii")})


def ed25519_verify(model: ContractModel, public_keys: dict[str, Ed25519PublicKey]) -> None:
    """public_keys : identifiant de clé -> clé publique. Le champ signed_by du modèle choisit la clé."""
    sig = getattr(model, SIGNATURE_FIELD, None)
    key_id = getattr(model, "signed_by", None)
    if not sig:
        raise SignatureError("signature absente")
    if key_id not in public_keys:
        raise SignatureError("clé de signature inconnue")
    try:
        public_keys[key_id].verify(base64.b64decode(sig), canonical_bytes(model))
    except InvalidSignature as exc:
        raise SignatureError("signature Ed25519 invalide") from exc
