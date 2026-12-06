"""Journal d'audit en ajout seul, chaîné par empreintes, et alertes."""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, JsonValue

from .base import AccountRef, ContractModel, Sha256Hex, ShortText, Slug, UtcDatetime
from .enums import Severity

AuditCategory = Literal[
    "ORDER", "RISK", "COMPLIANCE", "CONFIG", "SECURITY", "KILL_SWITCH", "DATA", "MODEL", "LAB", "CYCLE", "SYSTEM"
]


class AuditEvent(ContractModel):
    """hash = SHA-256(prev_hash + ``canonical_json`` de l'événement sans hash, ADR 0023). Toute rupture de chaîne est un
    incident. La charge n'accepte aucun nombre flottant (forme canonique) : décimaux en texte."""

    event_id: UUID
    seq: Annotated[int, Field(ge=0)]
    occurred_at: UtcDatetime
    actor: Slug  # service émetteur, jamais un secret ni un identifiant de connexion
    category: AuditCategory
    action: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.]{2,60}$")]
    subject_id: Annotated[str, Field(max_length=80)] | None = None
    payload: dict[str, JsonValue] = Field(default_factory=dict)
    prev_hash: Sha256Hex
    hash: Sha256Hex | None = None


class Alert(ContractModel):
    alert_id: UUID
    raised_at: UtcDatetime
    severity: Severity
    code: Annotated[str, Field(pattern=r"^[A-Z][A-Z0-9_]{2,60}$")]
    message: ShortText
    account_ref: AccountRef | None = None
    dedup_key: Annotated[str, Field(max_length=120)]
    channels: tuple[Literal["UI", "TELEGRAM", "EMAIL"], ...] = ("UI",)
