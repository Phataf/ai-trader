"""Gestionnaire de sources d'information (brouillon v0, à figer au début du lot 3).

Chaque fournisseur est un adaptateur déclaré par un SourceDescriptor ; en ajouter un ne modifie pas le reste du
système. Tout contenu collecté est en quarantaine : il est lu comme une donnée, jamais exécuté comme instruction.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field

from .base import ContractModel, NonNegativeDecimal, ShortText, Slug, Symbol, UtcDatetime

SourceKind = Literal[
    "MARKET_DATA", "CALENDAR", "NEWS", "SENTIMENT", "POSITIONING", "RESEARCH", "SOCIAL", "OFFICIAL", "OTHER"
]


class LicenceRights(ContractModel):
    """Les six droits vérifiés avant toute utilisation automatisée d'une source."""

    automated_collection: bool
    algorithmic_use: bool
    trading_decision: bool
    storage: bool
    send_to_ai_provider: bool
    model_training: bool
    evidence: ShortText  # contrat, article des conditions ou courriel qui fonde ces droits


class SourceDescriptor(ContractModel):
    source_id: Slug
    name: Annotated[str, Field(max_length=120)]
    kind: SourceKind
    access: Literal["API", "WEBSOCKET", "RSS", "FILE", "TERMINAL"]
    rights: LicenceRights
    cost_monthly_usd: NonNegativeDecimal = Decimal("0")
    quota_per_day: Annotated[int, Field(ge=0)] | None = None
    min_interval_seconds: Annotated[int, Field(ge=1)] = 60
    secret_ref: Annotated[str, Field(pattern=r"^[a-z0-9_.\-]+$")] | None = None
    fallback_source_id: Slug | None = None
    status: Literal["CANDIDATE", "ACTIVE", "SUSPENDED", "RETIRED"] = "CANDIDATE"


class SourceItem(ContractModel):
    item_id: UUID
    source_id: Slug
    fetched_at: UtcDatetime
    published_at: UtcDatetime | None = None
    kind: SourceKind
    title: Annotated[str, Field(max_length=500)] | None = None
    body: Annotated[str, Field(max_length=100_000)]
    url: Annotated[str, Field(max_length=2000)] | None = None
    symbols: tuple[Symbol, ...] = ()
    language: Annotated[str, Field(max_length=8)] = "en"
    content_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    quarantined: Literal[True] = True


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
