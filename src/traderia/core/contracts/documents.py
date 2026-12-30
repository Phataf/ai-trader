"""Documents signés en Ed25519 (C6, ADR 0008, 0023, 0036, 0046 et 0049) : enveloppe, réarmement après arrêt
d'urgence, déverrouillage du réel, décision du propriétaire sur le statut d'une stratégie, vérification quotidienne du
calendrier officiel intérimaire ; le type du plan de phase de recette, dont le contrat vit dans ``phase``.

Un document circule toujours dans une ``SignedEnvelope`` : la signature couvre le type, la version, la clé, la date
déclarée de signature et la charge canonique. Le service qui la reçoit vérifie la signature **avant** d'interpréter la
charge (``traderia.core.signing.open_envelope``). La date de signature est déclarée par le poste du propriétaire : elle
n'est jamais une référence de temps ; les délais (24 heures avant une hausse de risque, validité d'un réarmement)
partent de l'heure à laquelle le VPS a enregistré le document, mesurée par son horloge synchronisée (ADR 0023).

Mode réel : seuls les contrats et les refus existent (ADR 0006 et 0026). Aucun document de déverrouillage effectif,
aucune configuration réelle, aucun script d'activation n'est créé par le code ni par les tests.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Annotated, ClassVar, Final, Literal
from uuid import UUID

from pydantic import Field, JsonValue, model_validator

from .base import (
    AccountRef,
    ContractModel,
    Ed25519Signature,
    KeyId,
    Login,
    ServerName,
    Sha256Hex,
    ShortText,
    Slug,
    UtcDatetime,
    Version,
)
from .enums import KillSwitchLevel, ValidationStatus
from .lab import StrategyStatusChange
from .market import CalendarProducer

SignedDocumentType = Literal[
    "Mandate",
    "GlobalLossBudget",
    "QualificationCertificate",
    "RearmDocument",
    "RealUnlockDocument",
    "StrategyStatusDecision",
    "CalendarVerification",
    "RecettePhasePlan",
]

SIGNER_ROLE_BY_DOC_TYPE: Final[dict[str, str]] = {
    "Mandate": "owner",
    "GlobalLossBudget": "owner",
    "RearmDocument": "owner",
    "RealUnlockDocument": "owner",
    "QualificationCertificate": "gate",
    "StrategyStatusDecision": "owner",
    "CalendarVerification": "owner",
    "RecettePhasePlan": "owner",
}
"""Rôle de la clé autorisée à signer chaque type de document (ADR 0023). L'identifiant de clé commence par ce rôle
(``owner-2026``, ``gate-2026``) : même si un trousseau mélangeait les clés publiques, la clé de la porte ne peut pas
signer un mandat, ni la clé du propriétaire un certificat."""

KNOWN_SIGNED_VERSIONS: Final[Mapping[str, frozenset[int]]] = {
    "Mandate": frozenset({1, 2}),  # 2 : ADR 0051, ``guardian.qualified_ea_version``
    "GlobalLossBudget": frozenset({1}),
    "QualificationCertificate": frozenset({1}),
    "RearmDocument": frozenset({1}),
    "RealUnlockDocument": frozenset({1}),
    "StrategyStatusDecision": frozenset({1}),
    "CalendarVerification": frozenset({1}),
    "RecettePhasePlan": frozenset({1}),
}
"""Liste fermée des versions sous lesquelles chaque type de document a pu être signé (ADR 0034 §7). Elle sert à
vérifier un document archivé contre la version de sa signature (``signing.verify_archived_envelope``), en lecture
seule ; l'acceptation opérationnelle exige toujours la version courante (``open_envelope``, ADR 0023). Une montée de
version d'un document signé ajoute sa nouvelle version ici, sans jamais retirer les anciennes."""

MAX_REARM_VALIDITY: Final = timedelta(hours=24)
MAX_STATUS_DECISION_WINDOW: Final = timedelta(days=7)
MAX_REAL_UNLOCK_WINDOW: Final = timedelta(days=30)
MAX_CALENDAR_VERIFICATION_AGE: Final = timedelta(hours=24)
"""Fraîcheur maximale d'une vérification du calendrier officiel (ADR 0046, § 3), comptée depuis ``verified_at``."""
CALENDAR_VERIFICATION_STATEMENT: Final = (
    "J'ai vérifié ce jour cette version de la liste contre les pages des producteurs, et j'accepte les risques "
    "résiduels qu'elle déclare."
)
REAL_UNLOCK_ACKNOWLEDGEMENT: Final = (
    "Je déverrouille moi-même le trading réel sur ce compte, à mes risques, dans la fenêtre indiquée."
)


class SignedEnvelope(ContractModel):
    """Enveloppe d'un document signé. ``payload`` est la forme canonique du document (``canonical_value``).

    Version 2 (ADR 0036) : la liste fermée des types admet ``StrategyStatusDecision``. Version 3 (ADR 0046) : elle
    admet ``CalendarVerification``. Version 4 (ADR 0049) : elle admet ``RecettePhasePlan``. Le format signé ne change
    pas (``envelope_version`` reste 1) : toute enveloppe déjà signée reste valide et vérifiable telle quelle, sans
    nouvelle signature."""

    CONTRACT_VERSION: ClassVar[int] = 4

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


class StrategyStatusDecision(ContractModel):
    """Décision du propriétaire sur le statut d'une version exacte de stratégie, signée par sa clé (ADR 0036).

    La signature couvre la décision (``from_status`` -> ``to_status``), la stratégie et sa version, l'empreinte de sa
    spécification exacte (``strategy_spec_sha256``), la fenêtre de validité et les éléments anti-rejeu :
    ``decision_id`` (consommé une seule fois par le registre des statuts) et ``previous_change_id`` (tête du journal
    des statuts de cette version au moment de la décision : la décision ne s'applique plus après un autre
    changement). Le laboratoire enregistre ensuite le ``StrategyStatusChange`` correspondant
    (``status_change_refusals``).

    Portée : la démo seulement (``scope``). Une décision de statut n'autorise jamais le trading réel : le réel exige ses
    propres documents (déverrouillage, ADR 0006 et 0026 ; certificat de la porte statistique, ADR 0009), et
    ``OFFENSIVE_QUALIFIED`` cite un certificat signé par la porte, jamais par le propriétaire."""

    decision_id: UUID
    issued_at: UtcDatetime  # déclarée par le poste du propriétaire, informative
    valid_from: UtcDatetime
    valid_until: UtcDatetime  # exclue
    scope: Literal["DEMO"] = "DEMO"
    strategy_id: Slug
    version: Version
    strategy_spec_sha256: Sha256Hex  # empreinte de la StrategySpec au registre du laboratoire (payload_sha256)
    previous_change_id: UUID
    from_status: ValidationStatus
    to_status: ValidationStatus
    reason: Annotated[str, Field(min_length=1, max_length=4000)]
    evidence_experiment_ids: tuple[UUID, ...] = ()
    certificate_ref: Sha256Hex | None = None  # empreinte de l'enveloppe du certificat, pour la qualification

    @model_validator(mode="after")
    def _coherence(self) -> StrategyStatusDecision:
        if not (self.issued_at <= self.valid_from < self.valid_until):
            raise ValueError("fenêtre de validité : issued_at <= valid_from < valid_until")
        if self.valid_until - self.valid_from > MAX_STATUS_DECISION_WINDOW:
            raise ValueError("une décision de statut s'enregistre dans les 7 jours au plus")
        if len(set(self.evidence_experiment_ids)) != len(self.evidence_experiment_ids):
            raise ValueError("expérience citée deux fois")
        # les règles de transition sont celles du journal : la décision doit pouvoir y être enregistrée telle quelle
        try:
            self.as_status_change(change_id=self.decision_id, decided_at=self.valid_from)
        except ValueError as exc:
            raise ValueError(f"transition refusée par le journal des statuts : {exc}") from exc
        return self

    def as_status_change(self, *, change_id: UUID, decided_at: datetime) -> StrategyStatusChange:
        """Changement de statut que cette décision autorise (journal ``StrategyStatusChange``, ajout seul)."""
        return StrategyStatusChange(
            change_id=change_id,
            strategy_id=self.strategy_id,
            version=self.version,
            from_status=self.from_status,
            to_status=self.to_status,
            decided_at=decided_at,
            decided_by="OWNER",
            reason=self.reason,
            evidence_experiment_ids=self.evidence_experiment_ids,
            certificate_ref=self.certificate_ref,
        )


def status_change_refusals(
    change: StrategyStatusChange,
    decision: StrategyStatusDecision,
    *,
    spec_sha256: str,
    head_change_id: UUID | None,
    recorded_at: datetime,
) -> tuple[str, ...]:
    """Raisons de refuser l'enregistrement de ``change`` au titre de ``decision`` (vide : accepté).

    ``decision`` provient d'une enveloppe vérifiée (``open_envelope``, clé « owner-* »). ``spec_sha256`` est
    l'empreinte de la spécification enregistrée de la version visée ; ``head_change_id`` est le dernier changement
    enregistré pour cette version ; ``recorded_at`` est l'heure d'enregistrement mesurée par l'horloge du service.
    La consommation unique de ``decision_id`` est tenue par le registre des statuts (contrainte d'unicité)."""
    refusals: list[str] = []
    if change.decided_by != "OWNER":
        refusals.append("un changement autorisé par une décision signée est un acte du propriétaire")
    same = (
        change.strategy_id == decision.strategy_id
        and change.version == decision.version
        and change.from_status == decision.from_status
        and change.to_status == decision.to_status
        and change.reason == decision.reason
        and change.evidence_experiment_ids == decision.evidence_experiment_ids
        and change.certificate_ref == decision.certificate_ref
    )
    if not same:
        refusals.append("le changement ne reproduit pas exactement la décision signée")
    if spec_sha256 != decision.strategy_spec_sha256:
        refusals.append("la spécification enregistrée n'est pas celle que la décision vise")
    if head_change_id != decision.previous_change_id:
        refusals.append("le journal a changé depuis la décision (rejeu ou décision périmée)")
    for label, instant in (("decided_at", change.decided_at), ("recorded_at", recorded_at)):
        if not (decision.valid_from <= instant < decision.valid_until):
            refusals.append(f"{label} hors de la fenêtre de validité de la décision")
    return tuple(refusals)


class CalendarVerification(ContractModel):
    """Vérification quotidienne du calendrier officiel intérimaire, signée par une clé ``owner-*`` (ADR 0046, § 2
    et 3). Elle engage, pour un jour, une version exacte de la liste et de la table d'importance (versions et
    empreintes SHA-256 des fichiers) et les risques résiduels que la liste déclare.

    ``verified_at`` est déclarée par le propriétaire : elle n'ouvre qu'une fenêtre d'au plus 24 heures, jamais
    davantage ; l'horloge du service reste seule juge de « maintenant », et une date dans l'avenir est refusée."""

    verification_id: UUID
    verified_at: UtcDatetime
    list_id: UUID
    list_version: Version
    list_sha256: Sha256Hex
    importance_table_version: Version
    importance_table_sha256: Sha256Hex
    producers_checked: Annotated[tuple[CalendarProducer, ...], Field(min_length=1)]
    statement: str

    @model_validator(mode="after")
    def _coherence(self) -> CalendarVerification:
        if self.statement != CALENDAR_VERIFICATION_STATEMENT:
            raise ValueError("la déclaration de vérification est le texte fixe de l'ADR 0046")
        if list(self.producers_checked) != sorted(set(self.producers_checked)):
            raise ValueError("producteurs vérifiés : triés et sans doublon (forme canonique)")
        return self
