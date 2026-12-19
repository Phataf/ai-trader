"""Inscription au registre des dépenses d'IA (ADR 0041 révisée, n°7) : un document signé, autorisation ou révocation,
est vérifié, contrôlé contre le registre, puis inscrit par les seules fonctions d'écriture limitées de la base.

- **Vérification** : signature et contenu par le vérificateur injecté (celui de l'enveloppe signée vient avec N7-3).
- **Contrôle** : les règles du registre (``check_authorization``, ``check_revocation``) sur son état courant, à
  l'instant de l'horloge injectée. La base refait les mêmes contrôles sous verrou dans ``ai_spend_inscribe`` : ce
  contrôle-ci ne fait que refuser plus tôt, avec un motif clair, sans rien envoyer.
- **Écriture** : seulement avec un écrivain, qui appelle ``ai_spend_inscribe`` ou ``ai_spend_create_identity`` sous
  ``tia_spend_admin``, ouvert pour un temps court selon la procédure du propriétaire. Sans écrivain, rien n'est écrit.

Le rapport cite le genre, l'identifiant, la clé, l'empreinte et le rang ; jamais le contenu signé ni la signature.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Final, Literal, Protocol
from uuid import UUID

from traderia.core.ports import Clock

from .spend_authorization import AuthorizationVerifier, SpendRefusedError
from .spend_register import SpendRegister, check_authorization, check_revocation, sha256

RAW_MAX_BYTES: Final = 16_384  # égal à la borne de la table (``roles.SPEND_RAW_MAX_BYTES``, test)
# paramètres de ``tia.ai_spend_inscribe``, dans l'ordre de sa signature accordée au rôle d'écriture
SQL_PARAMETERS: Final = (
    "p_kind",
    "p_key_id",
    "p_document_id",
    "p_raw",
    "p_recorded_at",
    "p_deployment_id",
    "p_sequence",
    "p_issued_at",
    "p_valid_until",
    "p_revoked_document_id",
    "p_revoked_key_id",
)

Kind = Literal["AUTHORIZATION", "REVOCATION"]


@dataclass(frozen=True, slots=True)
class InscriptionCall:
    """Arguments d'un appel à ``ai_spend_inscribe``. Une révocation ne porte ni installation, ni séquence, ni dates."""

    kind: Kind
    key_id: str
    document_id: UUID
    raw: bytes
    recorded_at: datetime
    deployment_id: UUID | None = None
    sequence: int | None = None
    issued_at: datetime | None = None
    valid_until: datetime | None = None
    revoked_document_id: UUID | None = None
    revoked_key_id: str | None = None

    def arguments(self) -> tuple[object, ...]:
        """Valeurs dans l'ordre de ``SQL_PARAMETERS``."""
        return (
            self.kind,
            self.key_id,
            self.document_id,
            self.raw,
            self.recorded_at,
            self.deployment_id,
            self.sequence,
            self.issued_at,
            self.valid_until,
            self.revoked_document_id,
            self.revoked_key_id,
        )


class SpendRegisterWriter(Protocol):
    """Les deux fonctions d'écriture limitées, appelées sous ``tia_spend_admin``. Un refus de la base lève
    ``SpendRefusedError`` avec la règle, jamais une valeur."""

    def create_identity(self, deployment_id: UUID) -> None: ...

    def inscribe(self, call: InscriptionCall) -> int:
        """Rang attribué par la base."""
        ...


@dataclass(frozen=True, slots=True)
class InscriptionReport:
    kind: Kind
    document_id: UUID
    key_id: str
    raw_sha256: str
    recorded_at: datetime
    rank: int | None  # ``None`` : vérifié seulement, rien n'est inscrit

    def lines(self) -> tuple[str, ...]:
        what = "Autorisation" if self.kind == "AUTHORIZATION" else "Révocation"
        head = f"{what} {self.document_id}, clé {self.key_id}, empreinte {self.raw_sha256}"
        if self.rank is None:
            return (head, "Vérifiée ; rien n'est inscrit (ajoutez --write).")
        return (head, f"Inscrite au rang {self.rank}, reçue le {self.recorded_at.isoformat()}.")


@dataclass(frozen=True, slots=True)
class InscriptionBindings:
    """Ce que la commande branche : vérificateur, lecture du registre, écrivain et horloge."""

    verifier: AuthorizationVerifier
    register: SpendRegister
    writer: SpendRegisterWriter
    clock: Clock


def prepare(
    raw: bytes,
    *,
    kind: Kind,
    verifier: AuthorizationVerifier,
    register: SpendRegister,
    clock: Clock,
    deployment_id: UUID | None = None,
) -> InscriptionCall:
    """Vérifie et contrôle le document ; rend l'appel à faire, ou lève ``SpendRefusedError``. N'écrit rien."""
    if not 1 <= len(raw) <= RAW_MAX_BYTES:
        raise SpendRefusedError(f"document vide ou de plus de {RAW_MAX_BYTES} octets")
    received_at = clock.now()
    entries = register.entries()
    if kind == "AUTHORIZATION":
        verified = verifier.verify(raw)
        document = verified.payload
        if deployment_id is not None and document.deployment_id != deployment_id:
            raise SpendRefusedError("autorisation pour une autre installation que celle attendue")
        check_authorization(entries, verified, received_at=received_at)
        return InscriptionCall(
            kind="AUTHORIZATION",
            key_id=verified.key_id,
            document_id=document.document_id,
            raw=raw,
            recorded_at=received_at,
            deployment_id=document.deployment_id,
            sequence=document.sequence,
            issued_at=document.issued_at,
            valid_until=document.valid_until,
        )
    revocation = verifier.verify_revocation(raw)
    check_revocation(entries, revocation, received_at=received_at)
    return InscriptionCall(
        kind="REVOCATION",
        key_id=revocation.key_id,
        document_id=revocation.payload.document_id,
        raw=raw,
        recorded_at=received_at,
        revoked_document_id=revocation.payload.revoked_document_id,
        revoked_key_id=revocation.payload.revoked_key_id,
    )


def inscribe_document(
    raw: bytes,
    *,
    kind: Kind,
    verifier: AuthorizationVerifier,
    register: SpendRegister,
    clock: Clock,
    writer: SpendRegisterWriter | None,
    deployment_id: UUID | None = None,
) -> InscriptionReport:
    """Vérifie, contrôle, puis inscrit si un écrivain est donné. Un seul appel à l'écrivain, jamais de nouvel essai."""
    call = prepare(raw, kind=kind, verifier=verifier, register=register, clock=clock, deployment_id=deployment_id)
    rank = writer.inscribe(call) if writer is not None else None
    return InscriptionReport(
        kind=call.kind,
        document_id=call.document_id,
        key_id=call.key_id,
        raw_sha256=sha256(raw),
        recorded_at=call.recorded_at,
        rank=rank,
    )


def create_identity(deployment_id: UUID, *, writer: SpendRegisterWriter | None) -> tuple[str, ...]:
    """Nouvelle identité de l'installation (geste du propriétaire, après une restauration ou à l'installation)."""
    if writer is None:
        return ("Identité vérifiée ; rien n'est inscrit (ajoutez --write).",)
    writer.create_identity(deployment_id)
    return (f"Identité {deployment_id} inscrite.",)
