"""Signatures (ADR 0023) : forme canonique, HMAC-SHA256 pour les commandes internes, enveloppe Ed25519 pour les
documents du propriétaire et de la porte statistique.

Forme canonique : JSON trié, sans espaces, UTF-8 en NFC ; décimaux normalisés (``0.020`` et ``0.02`` donnent ``"0.02"``,
jamais d'exposant) ; dates en UTC au format ``AAAA-MM-JJTHH:MM:SS.ffffffZ`` ; UUID en minuscules ; énumérations par
leur valeur ; nombres flottants, ensembles et octets refusés.

Les données signées comportent toujours un domaine (``traderia.signature.v1``), le type et la version du document,
l'algorithme et l'identifiant de la clé : une signature valable pour un type de document ne l'est pour aucun autre.

Les clés viennent du coffre-fort (HMAC) ou du dossier des clés publiques. Aucune fonction de ce module ne journalise
une clé ni un contenu signé.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import Any, Final, cast
from uuid import UUID

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pydantic import BaseModel, ValidationError

from .contracts.base import ContractModel
from .contracts.documents import KNOWN_SIGNED_VERSIONS, SignedDocumentType, SignedEnvelope

SIGNATURE_DOMAIN: Final = b"traderia.signature.v1\n"
SIGNATURE_FIELD: Final = "signature"
HMAC_ALGORITHM: Final = "hmac-sha256"
ED25519_ALGORITHM: Final = "ed25519"
MIN_HMAC_KEY_BYTES: Final = 32

type CanonicalValue = bool | int | str | list[CanonicalValue] | dict[str, CanonicalValue] | None


class SignatureError(Exception):
    """Signature absente, invalide, d'une clé inconnue, ou document non conforme à son enveloppe."""


class CanonicalizationError(SignatureError):
    """Valeur sans forme canonique (flottant, ensemble, octets, date sans fuseau, décimal non fini)."""


# --- forme canonique ------------------------------------------------------------------------------------------


def _decimal_text(value: Decimal) -> str:
    """Écriture positionnelle exacte, sans zéro final ni exposant. N'utilise pas ``Decimal.normalize``, qui arrondit à
    la précision du contexte (28 chiffres) : deux montants différents auraient la même forme signée."""
    if not value.is_finite():
        raise CanonicalizationError("décimal non fini")
    if value.is_zero():
        return "0"
    sign, digit_tuple, exponent = value.as_tuple()
    assert isinstance(exponent, int)  # noqa: S101 (valeur finie)
    digits = list(digit_tuple)
    while exponent < 0 and digits[-1] == 0:
        digits.pop()
        exponent += 1
    text = "".join(str(d) for d in digits)
    if exponent >= 0:
        text += "0" * exponent
    else:
        point = len(text) + exponent
        text = "0." + "0" * -point + text if point <= 0 else text[:point] + "." + text[point:]
    return ("-" if sign else "") + text


def _datetime_text(value: datetime) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        raise CanonicalizationError("date sans fuseau")
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _nfc(value: str) -> str:
    return unicodedata.normalize("NFC", value)


# Types refusés : leur forme textuelle n'est pas unique ou fait perdre l'unité.
_REFUSED: Final[tuple[tuple[type, str], ...]] = (
    (float, "nombre flottant refusé dans une donnée signée ou chaînée : utiliser Decimal"),
    (timedelta, "durée refusée : exprimer la durée par son unité (secondes, jours)"),
)

# Conversions des valeurs simples. L'ordre compte : bool avant Enum et int (bool et IntEnum dérivent de int),
# datetime avant date (datetime dérive de date).
_SCALARS: Final[tuple[tuple[type, Callable[[Any], CanonicalValue]], ...]] = (
    (bool, bool),
    (Enum, lambda v: canonical_value(v.value)),
    (int, int),
    (Decimal, _decimal_text),
    (str, _nfc),
    (datetime, _datetime_text),
    (date, lambda v: v.isoformat()),
    (UUID, str),
)


def _canonical_mapping(value: Mapping[object, object]) -> dict[str, CanonicalValue]:
    out: dict[str, CanonicalValue] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise CanonicalizationError("clé de dictionnaire non textuelle")
        out[_nfc(key)] = canonical_value(item)
    return out


def canonical_value(value: object) -> CanonicalValue:
    """Convertit une valeur (modèle, décimal, date, UUID, énumération, conteneur) en valeur JSON canonique."""
    if value is None:
        return None
    if isinstance(value, BaseModel):
        return canonical_value(value.model_dump(mode="python"))
    if isinstance(value, Mapping):
        return _canonical_mapping(value)
    if isinstance(value, list | tuple):
        return [canonical_value(item) for item in value]
    for refused, reason in _REFUSED:
        if isinstance(value, refused):
            raise CanonicalizationError(reason)
    for kind, convert in _SCALARS:
        if isinstance(value, kind):
            return convert(value)
    raise CanonicalizationError(f"type sans forme canonique : {type(value).__name__}")


def _plain_json(value: object) -> bytes:
    """Sérialisation compacte d'une valeur JSON telle quelle, sans normalisation : sert à vérifier qu'une charge
    reçue est déjà sous forme canonique."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


def canonical_json(value: object) -> bytes:
    """JSON canonique (clés triées, séparateurs compacts, UTF-8)."""
    return json.dumps(
        canonical_value(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _signing_input(header: Mapping[str, object], body: object) -> bytes:
    return SIGNATURE_DOMAIN + canonical_json({**header, "body": body})


def chain_hash(record: ContractModel) -> str:
    """Empreinte d'un enregistrement chaîné (``AuditEvent``, ``LedgerEntry``) :
    ``SHA-256(prev_hash + JSON canonique de l'enregistrement sans son champ hash)``."""
    prev_hash = getattr(record, "prev_hash", None)
    if not isinstance(prev_hash, str):
        raise SignatureError("enregistrement non chaîné : prev_hash absent")
    body = record.model_dump(mode="python", exclude={"hash"})
    return sha256_hex(prev_hash.encode("ascii") + canonical_json(body))


# --- HMAC : commandes internes (service de contrôle -> passerelle) -----------------------------------------------


def _hmac_input(model: ContractModel) -> bytes:
    key_id = getattr(model, "key_id", None)
    if not key_id:
        raise SignatureError("identifiant de clé absent")
    body = model.model_dump(mode="python", exclude={SIGNATURE_FIELD})
    header = {
        "algorithm": HMAC_ALGORITHM,
        "doc_type": type(model).__name__,
        "doc_version": type(model).CONTRACT_VERSION,
        "key_id": key_id,
    }
    return _signing_input(header, body)


def _check_hmac_key(key: bytes) -> None:
    if len(key) < MIN_HMAC_KEY_BYTES:
        raise SignatureError(f"clé HMAC trop courte ({MIN_HMAC_KEY_BYTES} octets minimum)")


def hmac_sign[M: ContractModel](model: M, key: bytes) -> M:
    """Signe la commande avec la clé correspondant à son ``key_id``."""
    _check_hmac_key(key)
    digest = hmac.new(key, _hmac_input(model), hashlib.sha256).hexdigest()
    return model.model_copy(update={SIGNATURE_FIELD: digest})


def hmac_verify(model: ContractModel, keys: Mapping[str, bytes]) -> None:
    """Vérifie la signature avec la clé désignée par ``key_id`` parmi les clés acceptées (rotation : clé courante et
    clé précédente pendant le recouvrement)."""
    sig = getattr(model, SIGNATURE_FIELD, None)
    if not sig:
        raise SignatureError("signature absente")
    key_id = getattr(model, "key_id", None)
    if not isinstance(key_id, str) or key_id not in keys:
        raise SignatureError("clé de signature inconnue ou retirée")
    key = keys[key_id]
    _check_hmac_key(key)
    expected = hmac.new(key, _hmac_input(model), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        raise SignatureError("signature HMAC invalide")


# --- Enveloppe Ed25519 : documents du propriétaire et de la porte -----------------------------------------------


_ENVELOPE_HEADER: Final = ("algorithm", "doc_type", "doc_version", "envelope_version", "key_id", "signed_at")


def _envelope_input(fields: Mapping[str, object]) -> bytes:
    return _signing_input({name: fields[name] for name in _ENVELOPE_HEADER}, fields["payload"])


@dataclass(frozen=True, slots=True)
class Verified[M: ContractModel]:
    """Document dont l'enveloppe a été vérifiée. ``envelope_sha256`` identifie exactement ce qui a été signé
    (anti-rejeu, registre des versions de mandat)."""

    document: M
    key_id: str
    envelope_sha256: str
    signed_at: datetime


def seal(document: ContractModel, private_key: Ed25519PrivateKey, key_id: str, signed_at: datetime) -> SignedEnvelope:
    """Produit l'enveloppe signée d'un document (CLI du propriétaire, évaluateur de la porte, tests)."""
    fields: dict[str, object] = {
        "envelope_version": 1,
        "doc_type": cast(SignedDocumentType, type(document).__name__),
        "doc_version": type(document).CONTRACT_VERSION,
        "algorithm": ED25519_ALGORITHM,
        "key_id": key_id,
        "signed_at": signed_at,
        "payload": canonical_value(document),
    }
    signature = base64.b64encode(private_key.sign(_envelope_input(fields))).decode("ascii")
    return SignedEnvelope.model_validate({**fields, "signature": signature})


def open_envelope[M: ContractModel](
    envelope: SignedEnvelope, model_type: type[M], public_keys: Mapping[str, Ed25519PublicKey]
) -> Verified[M]:
    """Vérifie l'enveloppe **avant** d'interpréter son contenu, puis valide le document et exige que la charge soit
    exactement la forme canonique du document obtenu (aucune ambiguïté entre ce qui est signé et ce qui est cru)."""
    if envelope.doc_type != model_type.__name__:
        raise SignatureError("type de document inattendu")
    if envelope.doc_version != model_type.CONTRACT_VERSION:
        raise SignatureError("version de document obsolète ou inconnue")
    if envelope.key_id not in public_keys:
        raise SignatureError("clé de signature inconnue ou retirée")
    if _plain_json(envelope.payload) != canonical_json(envelope.payload):
        # sinon deux enveloppes différentes (par exemple « é » composé ou décomposé) porteraient la même signature
        raise SignatureError("charge signée non canonique")
    data = _envelope_input(envelope.model_dump(mode="python"))
    try:
        raw = base64.b64decode(envelope.signature, validate=True)
        public_keys[envelope.key_id].verify(raw, data)
    except (InvalidSignature, binascii.Error, ValueError) as exc:
        raise SignatureError("signature Ed25519 invalide") from exc
    try:
        document = model_type.model_validate(envelope.payload)
    except ValidationError as exc:
        raise SignatureError("document signé mais non conforme à son contrat") from exc
    if canonical_json(document) != canonical_json(envelope.payload):
        raise SignatureError("charge signée non canonique")
    return Verified(
        document=document, key_id=envelope.key_id, envelope_sha256=sha256_hex(data), signed_at=envelope.signed_at
    )


@dataclass(frozen=True, slots=True)
class ArchivedDocument:
    """Document archivé dont la signature a été vérifiée contre la version sous laquelle il a été signé (ADR 0034
    §7). Lecture seule : ``payload_canonical`` est exactement la charge signée (octets immuables), jamais
    réinterprétée par un contrat d'une autre version, ni convertie, ni re-signée. Ce n'est pas une autorisation :
    l'acceptation opérationnelle passe par ``open_envelope``, qui exige la version courante."""

    doc_type: str
    doc_version: int
    key_id: str
    signed_at: datetime
    envelope_sha256: str
    payload_canonical: bytes


def verify_archived_envelope(
    envelope: SignedEnvelope,
    public_keys: Mapping[str, Ed25519PublicKey],
    known_versions: Mapping[str, frozenset[int]] = KNOWN_SIGNED_VERSIONS,
) -> ArchivedDocument:
    """Vérifie un document archivé, quelle que soit la version courante de son contrat, sur la liste fermée des
    versions connues (``KNOWN_SIGNED_VERSIONS``). L'enveloppe n'est pas modifiée ; une version inconnue, une charge
    non canonique ou une signature invalide sont refusées."""
    if envelope.doc_version not in known_versions.get(envelope.doc_type, frozenset()):
        raise SignatureError("version de document inconnue pour ce type")
    if envelope.key_id not in public_keys:
        raise SignatureError("clé de signature inconnue ou retirée")
    payload = _plain_json(envelope.payload)
    if payload != canonical_json(envelope.payload):
        raise SignatureError("charge signée non canonique")
    data = _envelope_input(envelope.model_dump(mode="python"))
    try:
        raw = base64.b64decode(envelope.signature, validate=True)
        public_keys[envelope.key_id].verify(raw, data)
    except (InvalidSignature, binascii.Error, ValueError) as exc:
        raise SignatureError("signature Ed25519 invalide") from exc
    return ArchivedDocument(
        doc_type=envelope.doc_type,
        doc_version=envelope.doc_version,
        key_id=envelope.key_id,
        signed_at=envelope.signed_at,
        envelope_sha256=sha256_hex(data),
        payload_canonical=payload,
    )


def public_key_from_raw(raw: bytes) -> Ed25519PublicKey:
    """Clé publique Ed25519 depuis ses 32 octets bruts (fichiers ``config/keys/*.pub``, chargés au jalon 1.1)."""
    return Ed25519PublicKey.from_public_bytes(raw)


__all__ = [
    "ED25519_ALGORITHM",
    "HMAC_ALGORITHM",
    "MIN_HMAC_KEY_BYTES",
    "SIGNATURE_DOMAIN",
    "SIGNATURE_FIELD",
    "ArchivedDocument",
    "CanonicalValue",
    "CanonicalizationError",
    "SignatureError",
    "Verified",
    "canonical_json",
    "canonical_value",
    "chain_hash",
    "hmac_sign",
    "hmac_verify",
    "open_envelope",
    "public_key_from_raw",
    "seal",
    "sha256_hex",
    "verify_archived_envelope",
]
