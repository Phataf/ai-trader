"""Documents signés en Ed25519 (C6, ADR 0008 et 0023) : enveloppe, réarmement après arrêt d'urgence, déverrouillage
du réel.

Un document circule toujours dans une ``SignedEnvelope`` : la signature couvre le type, la version, la clé, la date
déclarée de signature et la charge canonique. Le service qui la reçoit vérifie la signature **avant** d'interpréter la
charge (``traderia.core.signing.open_envelope``). La date de signature est déclarée par le poste du propriétaire : elle
n'est jamais une référence de temps ; les délais (24 heures avant une hausse de risque, validité d'un réarmement)
partent de l'heure à laquelle le VPS a enregistré le document, mesurée par son horloge synchronisée (ADR 0023).

Mode réel : seuls les contrats et les refus existent (ADR 0006 et 0026). Aucun document de déverrouillage effectif,
aucune configuration réelle, aucun script d'activation n'est créé par le code ni par les tests.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Annotated, Final, Literal
from uuid import UUID

from pydantic import Field, JsonValue, model_validator

from .base import (
    AccountRef,
    ContractModel,
    Ed25519Signature,
    KeyId,
    Login,
    ServerName,
    ShortText,
    Slug,
    UtcDatetime,
)
from .enums import KillSwitchLevel

SignedDocumentType = Literal[
    "Mandate", "GlobalLossBudget", "QualificationCertificate", "RearmDocument", "RealUnlockDocument"
]

SIGNER_ROLE_BY_DOC_TYPE: Final[dict[str, str]] = {
    "Mandate": "owner",
    "GlobalLossBudget": "owner",
    "RearmDocument": "owner",
    "RealUnlockDocument": "owner",
    "QualificationCertificate": "gate",
}
"""Rôle de la clé autorisée à signer chaque type de document (ADR 0023). L'identifiant de clé commence par ce rôle
(``owner-2026``, ``gate-2026``) : même si un trousseau mélangeait les clés publiques, la clé de la porte ne peut pas
signer un mandat, ni la clé du propriétaire un certificat."""

MAX_REARM_VALIDITY: Final = timedelta(hours=24)
MAX_REAL_UNLOCK_WINDOW: Final = timedelta(days=30)
REAL_UNLOCK_ACKNOWLEDGEMENT: Final = (
    "Je déverrouille moi-même le trading réel sur ce compte, à mes risques, dans la fenêtre indiquée."
)


class SignedEnvelope(ContractModel):
    """Enveloppe d'un document signé. ``payload`` est la forme canonique du document (``canonical_value``)."""

    envelope_version: Literal[1] = 1
    doc_type: SignedDocumentType
    doc_version: Annotated[int, Field(ge=1)]
    algorithm: Literal["ed25519"] = "ed25519"
    key_id: KeyId
    signed_at: UtcDatetime  # déclarée par le signataire : informative, jamais une référence de temps
    payload: dict[str, JsonValue]
    signature: Ed25519Signature

    @model_validator(mode="after")
    def _signer_role(self) -> SignedEnvelope:
        role = SIGNER_ROLE_BY_DOC_TYPE[self.doc_type]
        if not self.key_id.startswith(f"{role}-"):
            raise ValueError(f"un document {self.doc_type} est signé par une clé « {role}-* »")
        return self


class RearmDocument(ContractModel):
    """Réarmement après un arrêt d'urgence, signé par la clé du propriétaire. Il vise un arrêt précis
    (``lock_command_id``) : il ne peut pas lever un arrêt ultérieur. Il ne lève jamais le verrou du budget global de
    perte, qui exige un nouveau mandat signé (ADR 0025 et 0028). Telegram ne peut pas réarmer."""

    document_id: UUID
    issued_at: UtcDatetime
    valid_until: UtcDatetime
    account_refs: Annotated[tuple[AccountRef, ...], Field(min_length=1)]
    lock_command_id: UUID  # KillSwitchCommand dont l'effet est levé
    lock_level: KillSwitchLevel
    reason: ShortText

    @model_validator(mode="after")
    def _coherence(self) -> RearmDocument:
        if self.lock_level is KillSwitchLevel.NONE:
            raise ValueError("un réarmement lève un arrêt effectif")
        if self.valid_until <= self.issued_at:
            raise ValueError("valid_until doit suivre issued_at")
        if self.valid_until - self.issued_at > MAX_REARM_VALIDITY:
            raise ValueError("un document de réarmement vaut au plus 24 heures")
        return self


class RealUnlockDocument(ContractModel):
    """Contrat du déverrouillage du réel (ADR 0006). Sa vérification refuse toujours tant que
    ``REAL_TRADING_AVAILABLE`` est faux (ADR 0026) ; il n'en existe aucun exemplaire dans le dépôt."""

    document_id: UUID
    issued_at: UtcDatetime
    account_ref: Annotated[str, Field(pattern=r"^xm-real-[a-z0-9\-]+$", max_length=40)]
    expected_login: Login
    expected_server: ServerName
    valid_from: UtcDatetime
    valid_until: UtcDatetime
    mandate_id: Slug
    mandate_version: Annotated[int, Field(ge=1)]
    acknowledgement: Literal[
        "Je déverrouille moi-même le trading réel sur ce compte, à mes risques, dans la fenêtre indiquée."
    ]

    @model_validator(mode="after")
    def _coherence(self) -> RealUnlockDocument:
        if self.valid_until <= self.valid_from:
            raise ValueError("valid_until doit suivre valid_from")
        if self.valid_until - self.valid_from > MAX_REAL_UNLOCK_WINDOW:
            raise ValueError("la fenêtre de déverrouillage du réel est de 30 jours au plus")
        if self.valid_from < self.issued_at:
            raise ValueError("la fenêtre commence après l'émission du document")
        return self
