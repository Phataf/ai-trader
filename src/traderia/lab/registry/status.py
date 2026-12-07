"""Décisions du propriétaire sur les statuts : écriture vérifiée et lecture vérifiée (ADR 0036, point 6).

La base contrôle la **structure** d'une ligne ``OWNER`` (enveloppe présente, champs concordants, tête du journal,
fenêtre d'enregistrement) ; elle ne vérifie pas la signature Ed25519. Ce module le fait, des deux côtés :

- ``PgLabRegistry.record_owner_status`` : ``open_envelope`` (clés ``owner-*`` seulement) **avant** toute écriture,
  puis ``status_change_refusals`` contre la spécification enregistrée, la tête du journal et l'horloge du service ;
- ``verify_status_journal`` : relit tout le journal d'une version et revérifie chaque ligne ``OWNER`` (empreinte du
  texte stocké, signature, concordance). Une ligne qui échoue est tenue pour **inexistante** : le statut retombe sur
  le dernier changement vérifié, et l'anomalie est rendue (et journalisée), jamais tue. Les lignes qui suivent une
  ligne non vérifiée dépendent d'elle (journal lié à sa tête) : elles ne comptent pas non plus.

Seule cette lecture vérifiée donne un statut à un consommateur. La fenêtre d'une décision ne borne que son
enregistrement (ADR 0036, point 7) : une fenêtre échue ne retire rien à une ligne déjà enregistrée. Un statut
enregistré ne vaut jamais qualification.

``verify_status_journal`` ne dépend d'aucune base : la coordination peut la déplacer vers un paquet que le contrôle a
le droit d'importer (jalon 1.6), sans la réécrire.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Final
from uuid import UUID

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from pydantic import ValidationError

from traderia.core.contracts import SignedEnvelope, StrategyStatusDecision, ValidationStatus
from traderia.core.contracts.documents import status_change_refusals
from traderia.core.contracts.lab import StrategyStatusChange
from traderia.core.signing import SignatureError, open_envelope
from traderia.lab.registry.errors import LabRegistryError

OWNER_KEY_PREFIX: Final = "owner-"


class OwnerDecisionRefusedError(LabRegistryError):
    """Décision du propriétaire refusée avant toute écriture (signature, clé, concordance, journal, fenêtre)."""

    def __init__(self, reasons: Sequence[str]) -> None:
        self.reasons = tuple(reasons)
        super().__init__("décision du propriétaire refusée : " + " ; ".join(self.reasons))


def owner_keys(public_keys: Mapping[str, Ed25519PublicKey]) -> dict[str, Ed25519PublicKey]:
    """Clés publiques du propriétaire seulement (``owner-*``) : une clé de la porte ne signe jamais un statut, et
    aucune clé n'est jamais lue dans une ligne du registre."""
    return {key_id: key for key_id, key in public_keys.items() if key_id.startswith(OWNER_KEY_PREFIX)}


def open_owner_decision(
    envelope: SignedEnvelope, public_keys: Mapping[str, Ed25519PublicKey]
) -> tuple[StrategyStatusDecision, str]:
    """Vérifie la signature (clé ``owner-*``) puis le document ; rend la décision et l'empreinte de ce qui est
    signé. ``OwnerDecisionRefusedError`` sinon."""
    try:
        verified = open_envelope(envelope, StrategyStatusDecision, owner_keys(public_keys))
    except SignatureError as error:
        raise OwnerDecisionRefusedError([str(error)]) from error
    return verified.document, verified.envelope_sha256


@dataclass(frozen=True)
class JournalRow:
    """Une ligne du journal des statuts telle que stockée (rien n'y est cru)."""

    change_id: UUID
    seq: int
    previous_change_id: UUID | None
    payload: str
    owner_decision_id: UUID | None = None
    owner_envelope: str | None = None
    owner_envelope_sha256: str | None = None


@dataclass(frozen=True)
class StatusAnomaly:
    """Anomalie critique : une ligne du journal ne compte pas pour le statut."""

    change_id: UUID
    seq: int
    reason: str


@dataclass(frozen=True)
class VerifiedStatus:
    """Statut d'une version d'après les seuls changements vérifiés. ``status`` vaut ``None`` sans changement
    vérifié. Toute anomalie est critique : elle se signale au propriétaire, elle n'est jamais ignorée."""

    strategy_id: str
    version: str
    status: ValidationStatus | None
    change_id: UUID | None
    anomalies: tuple[StatusAnomaly, ...] = ()

    @property
    def critical(self) -> bool:
        return bool(self.anomalies)


def _stored_decision(row: JournalRow, keys: Mapping[str, Ed25519PublicKey]) -> StrategyStatusDecision | str:
    """Décision de l'enveloppe stockée, revérifiée (empreinte du texte, signature) ; sinon le motif du refus."""
    if row.owner_envelope is None or row.owner_envelope_sha256 is None or row.owner_decision_id is None:
        return "ligne OWNER sans enveloppe"
    if hashlib.sha256(row.owner_envelope.encode("utf-8")).hexdigest() != row.owner_envelope_sha256:
        return "empreinte de l'enveloppe stockée différente"
    try:
        return open_owner_decision(SignedEnvelope.model_validate_json(row.owner_envelope), keys)[0]
    except ValidationError:
        return "enveloppe illisible"
    except OwnerDecisionRefusedError as error:
        return " ; ".join(error.reasons)


def _owner_row_refusals(
    row: JournalRow, change: StrategyStatusChange, spec_sha256: str | None, keys: Mapping[str, Ed25519PublicKey]
) -> tuple[str, ...]:
    decision = _stored_decision(row, keys)
    if isinstance(decision, str):
        return (decision,)
    if decision.decision_id != row.owner_decision_id:
        return ("identifiant de décision différent de l'enveloppe",)
    if spec_sha256 is None:
        return ("spécification de la version absente du registre",)
    return status_change_refusals(
        change,
        decision,
        spec_sha256=spec_sha256,
        head_change_id=row.previous_change_id,
        recorded_at=change.decided_at,  # la fenêtre ne borne que l'enregistrement (ADR 0036, point 7)
    )


def verify_status_journal(
    strategy_id: str,
    version: str,
    rows: Sequence[JournalRow],
    spec_sha256: str | None,
    public_keys: Mapping[str, Ed25519PublicKey],
) -> VerifiedStatus:
    """Statut vérifié d'une version : chaque ligne doit suivre la précédente, et chaque ligne ``OWNER`` porter une
    décision signée valide qui la reproduit. Au premier échec, ce changement et ceux qui en dépendent sont ignorés."""
    keys = owner_keys(public_keys)
    status: ValidationStatus | None = None
    head: UUID | None = None
    anomalies: list[StatusAnomaly] = []
    for row in sorted(rows, key=lambda r: r.seq):
        if anomalies:
            anomalies.append(StatusAnomaly(row.change_id, row.seq, "postérieur à un changement non vérifié"))
            continue
        reasons: tuple[str, ...]
        try:
            change = StrategyStatusChange.model_validate_json(row.payload)
        except ValidationError:
            reasons = ("changement illisible",)
        else:
            if (change.change_id, change.strategy_id, change.version) != (row.change_id, strategy_id, version):
                reasons = ("changement d'une autre ligne ou d'une autre version",)
            elif row.previous_change_id != head or change.from_status != status:
                reasons = ("journal non lié à sa tête",)
            elif change.decided_by == "OWNER":
                reasons = _owner_row_refusals(row, change, spec_sha256, keys)
            else:
                reasons = ("enveloppe sur une ligne du laboratoire",) if row.owner_envelope is not None else ()
        if reasons:
            anomalies.append(StatusAnomaly(row.change_id, row.seq, " ; ".join(reasons)))
            continue
        status, head = change.to_status, change.change_id
    return VerifiedStatus(strategy_id, version, status, head, tuple(anomalies))


__all__ = [
    "OWNER_KEY_PREFIX",
    "JournalRow",
    "OwnerDecisionRefusedError",
    "StatusAnomaly",
    "VerifiedStatus",
    "open_owner_decision",
    "owner_keys",
    "verify_status_journal",
]
