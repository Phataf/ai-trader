"""Gestionnaire de sources d'information (candidat au gel v1, ADR 0038).

Chaque fournisseur est un adaptateur déclaré par un SourceDescriptor ; en ajouter un ne modifie pas le reste du
système. Tout contenu collecté est en quarantaine : il est lu comme une donnée, jamais exécuté comme instruction.

Droits : refus par défaut. Un droit vaut « non » tant qu'il n'est pas établi par une preuve écrite (décision du
propriétaire du 2026-12-07). Disponibilité temporelle : ``available_at`` est l'instant où le système savait vraiment ;
en direct c'est l'instant de collecte, en historique c'est un millésime officiel ou une affirmation du fournisseur,
cette dernière n'étant jamais confirmatoire.

Facturation : seule une source ``FREE`` est gratuite. Un abonnement, une facturation à l'usage, une offre gratuite qui
devient payante au-delà d'un quota ou une facturation inconnue rendent la source payante (``paid``).

Un import manuel (fichier déposé par le propriétaire) n'est pas une acquisition de la v1 : ``access = FILE`` désigne
un fichier téléchargé par programme depuis l'interface officielle de la source (ADR 0038 § 4).
"""

from __future__ import annotations

import hashlib
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from .base import ContractModel, NonNegativeDecimal, Probability, ShortText, Slug, Symbol, UtcDatetime
from .enums import DataOrigin

SourceKind = Literal[
    "MARKET_DATA",
    "CALENDAR",
    "NEWS",
    "MACRO",
    "FUNDAMENTAL",
    "SENTIMENT",
    "POSITIONING",
    "RESEARCH",
    "SOCIAL",
    "OFFICIAL",
    "OTHER",
]
SourceAccess = Literal["API", "WEBSOCKET", "RSS", "FILE", "TERMINAL"]
LicenceKind = Literal["PUBLIC", "PERSONAL", "INTERNAL_COMMERCIAL", "ENTERPRISE"]
SourceBilling = Literal["FREE", "SUBSCRIPTION", "USAGE", "UNKNOWN"]
SourceUse = Literal[
    "AUTOMATED_COLLECTION",
    "STORAGE",
    "TRANSFORMATION",
    "DISPLAY",
    "AI_TRANSMISSION",
    "ALGORITHMIC_USE",
    "TRADING_DECISION",
    "MODEL_TRAINING",
]
Acquisition = Literal["LIVE", "HISTORICAL_DOWNLOAD", "SIMULATED"]
AvailabilityBasis = Literal["OBSERVED_FETCH", "OFFICIAL_VINTAGE", "PROVIDER_CLAIM"]

ALL_USES: tuple[SourceUse, ...] = (
    "AUTOMATED_COLLECTION",
    "STORAGE",
    "TRANSFORMATION",
    "DISPLAY",
    "AI_TRANSMISSION",
    "ALGORITHMIC_USE",
    "TRADING_DECISION",
    "MODEL_TRAINING",
)

ItemText = Annotated[str, Field(max_length=100_000)]
SecretRef = Annotated[str, Field(pattern=r"^[a-z0-9_.\-]+$", max_length=80)]
Url = Annotated[str, Field(max_length=2000, pattern=r"^https?://")]


class LicenceRights(ContractModel):
    """Droits d'usage d'une source, vérifiés avant chaque usage. Refus par défaut : un droit non établi vaut faux, et
    tout droit accordé cite sa preuve (article des conditions, contrat, courriel) et la date de lecture."""

    automated_collection: bool = False  # collecte par programme, dans les limites de l'interface officielle
    storage: bool = False  # conservation d'une copie
    transformation: bool = False  # normalisation, résumé, données dérivées
    display: bool = False  # affichage au propriétaire dans l'interface
    ai_transmission: bool = False  # transmission à un fournisseur de modèles d'IA
    algorithmic_use: bool = False  # usage par un algorithme
    trading_decision: bool = False  # fondement d'une décision de trading
    model_training: bool = False  # apprentissage d'un modèle
    evidence: ShortText = ""  # contrat, article des conditions ou courriel qui fonde ces droits
    terms_url: Url | None = None
    reviewed_on: date | None = None  # date de lecture des conditions

    def allows(self, use: SourceUse) -> bool:
        return {
            "AUTOMATED_COLLECTION": self.automated_collection,
            "STORAGE": self.storage,
            "TRANSFORMATION": self.transformation,
            "DISPLAY": self.display,
            "AI_TRANSMISSION": self.ai_transmission,
            "ALGORITHMIC_USE": self.algorithmic_use,
            "TRADING_DECISION": self.trading_decision,
            "MODEL_TRAINING": self.model_training,
        }[use]

    @property
    def granted(self) -> frozenset[SourceUse]:
        return frozenset(u for u in ALL_USES if self.allows(u))

    @model_validator(mode="after")
    def _coherence(self) -> LicenceRights:
        if self.granted and (not self.evidence.strip() or self.reviewed_on is None):
            raise ValueError("un droit accordé cite sa preuve et la date de lecture des conditions")
        return self


class SourceFallback(ContractModel):
    kind: SourceKind
    source_id: Slug


class SourceDescriptor(ContractModel):
    """Déclaration d'un adaptateur : accès, licence, droits, quotas, coûts et secours par type de donnée."""

    source_id: Slug
    name: Annotated[str, Field(min_length=1, max_length=120)]
    kinds: Annotated[tuple[SourceKind, ...], Field(min_length=1, max_length=11)]
    access: SourceAccess
    licence_kind: LicenceKind
    billing: SourceBilling  # sans valeur par défaut : la facturation se déclare
    rights: LicenceRights
    cost_monthly_usd: NonNegativeDecimal = Decimal("0")
    quota_per_day: Annotated[int, Field(ge=0)] | None = None
    quota_per_month: Annotated[int, Field(ge=0)] | None = None
    min_interval_seconds: Annotated[int, Field(ge=1)] = 60
    secret_ref: SecretRef | None = None  # NOM de l'entrée du coffre-fort, jamais la clé
    fallbacks: Annotated[tuple[SourceFallback, ...], Field(max_length=11)] = ()
    reliability_prior: Probability | None = None
    status: Literal["CANDIDATE", "ACTIVE", "SUSPENDED", "RETIRED"] = "CANDIDATE"

    @property
    def paid(self) -> bool:
        """Payante dès que la facturation n'est pas ``FREE`` : abonnement, usage ou facturation inconnue."""
        return self.billing != "FREE"

    def fallback_for(self, kind: SourceKind) -> str | None:
        return next((f.source_id for f in self.fallbacks if f.kind == kind), None)

    @model_validator(mode="after")
    def _coherence(self) -> SourceDescriptor:
        if len(set(self.kinds)) != len(self.kinds):
            raise ValueError("type de donnée en double")
        fallback_kinds = [f.kind for f in self.fallbacks]
        if len(set(fallback_kinds)) != len(fallback_kinds):
            raise ValueError("un seul secours par type de donnée")
        if any(f.kind not in self.kinds for f in self.fallbacks):
            raise ValueError("un secours couvre un type que la source fournit")
        if any(f.source_id == self.source_id for f in self.fallbacks):
            raise ValueError("une source n'est pas son propre secours")
        if self.status == "ACTIVE" and not self.rights.automated_collection:
            raise ValueError("une source active a le droit de collecte automatisée")
        if self.billing == "FREE" and self.cost_monthly_usd != 0:
            raise ValueError("une source gratuite n'a pas de coût mensuel")
        if self.billing == "SUBSCRIPTION" and self.cost_monthly_usd == 0:
            raise ValueError("un abonnement déclare son prix mensuel ; un prix inconnu se déclare UNKNOWN")
        return self


class SourceItem(ContractModel):
    """Contenu collecté, en quarantaine : une donnée, jamais une instruction.

    Provenance (décision du propriétaire du 2026-12-07) : ``data_origin`` garde l'énumération commune ;
    ``acquisition``, ``availability_basis``, ``revision`` et ``vintage`` distinguent l'information reçue en direct,
    l'historique téléchargé, la donnée révisée et la simulation. Une observation XM n'est jamais un ``SourceItem``.
    """

    item_id: UUID
    source_id: Slug
    kind: SourceKind
    data_origin: DataOrigin
    acquisition: Acquisition
    fetched_at: UtcDatetime  # horloge du système à la collecte
    published_at: UtcDatetime | None = None  # déclaré par la source, non fiable
    available_at: UtcDatetime  # instant où le système savait vraiment
    availability_basis: AvailabilityBasis
    revision: Annotated[int, Field(ge=1)] = 1
    supersedes: UUID | None = None  # révision précédente du même contenu
    vintage: date | None = None  # millésime officiel (macroéconomie)
    external_ref: Annotated[str, Field(min_length=1, max_length=300)] | None = None  # identifiant chez la source
    title: Annotated[str, Field(max_length=500)] | None = None
    body: ItemText
    url: Url | None = None  # donnée non fiable : jamais suivie automatiquement, jamais un lien actif pour l'agent
    symbols: Annotated[tuple[Symbol, ...], Field(max_length=50)] = ()
    language: Annotated[str, Field(min_length=2, max_length=8)] = "en"
    content_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    rights: LicenceRights  # droits en vigueur à la collecte
    quarantined: Literal[True] = True
    untrusted: Literal[True] = True

    @property
    def confirmatory_timing(self) -> bool:
        """La disponibilité est prouvée (collecte observée ou millésime officiel), pas seulement affirmée."""
        return self.availability_basis != "PROVIDER_CLAIM"

    @staticmethod
    def digest(title: str | None, body: str) -> str:
        return hashlib.sha256(f"{title or ''}\n{body}".encode()).hexdigest()

    @model_validator(mode="after")
    def _coherence(self) -> SourceItem:
        if self.content_sha256 != self.digest(self.title, self.body):
            raise ValueError("content_sha256 ne correspond pas au contenu")
        if self.data_origin in {DataOrigin.XM_DEMO, DataOrigin.XM_REAL}:
            raise ValueError("une source externe n'est jamais une observation XM")
        if (self.acquisition == "SIMULATED") != (self.data_origin is DataOrigin.SIMULATED):
            raise ValueError("une acquisition simulée a une provenance SIMULATED, et réciproquement")
        if self.acquisition == "LIVE" and (
            self.availability_basis != "OBSERVED_FETCH" or self.available_at != self.fetched_at
        ):
            raise ValueError("en direct, la disponibilité est l'instant de collecte")
        if self.acquisition == "HISTORICAL_DOWNLOAD" and self.availability_basis == "OBSERVED_FETCH":
            raise ValueError("un historique téléchargé ne prouve pas sa disponibilité par la collecte")
        if self.available_at > self.fetched_at:
            raise ValueError("un contenu n'est pas disponible après sa collecte")
        if self.availability_basis == "OFFICIAL_VINTAGE" and self.vintage is None:
            raise ValueError("une disponibilité par millésime nomme le millésime")
        if (self.revision > 1) != (self.supersedes is not None):
            raise ValueError("une révision ultérieure cite la précédente, et seulement elle")
        if self.supersedes == self.item_id:
            raise ValueError("un contenu ne se remplace pas lui-même")
        if not self.rights.automated_collection:
            raise ValueError("un contenu collecté suppose le droit de collecte automatisée")
        return self


class SourceContribution(ContractModel):
    """Mesure de l'apport d'une source : décisions avec et sans elle sur les mêmes situations.

    La fenêtre se compte en jours de trading (40 par défaut, voir EvaluationWindows), jamais en cycles financiers.
    """

    source_id: Slug
    window_start: UtcDatetime
    window_end: UtcDatetime
    trading_days: Annotated[int, Field(ge=0)]
    situations_compared: Annotated[int, Field(ge=0)]
    delta_net_r_per_decision: Decimal | None = None
    p_value_one_sided: Annotated[Decimal, Field(ge=0, le=1)] | None = None
    reliability_score: Annotated[Decimal, Field(ge=0, le=1)] | None = None
    cost_usd: NonNegativeDecimal
    recommendation: Literal["KEEP", "WATCH", "CANCEL"]

    @model_validator(mode="after")
    def _coherence(self) -> SourceContribution:
        if self.window_end <= self.window_start:
            raise ValueError("fenêtre vide")
        return self
