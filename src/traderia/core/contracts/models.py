"""Passerelle de modèles agnostique : registre, requêtes et réponses (brouillon v0, à figer au début du lot 3).

Les clés des fournisseurs ne figurent jamais ici : secret_ref nomme une entrée du coffre-fort, que seule la
passerelle de modèles lit. Chaque fournisseur déclare les classes de données qu'il a le droit de recevoir.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, JsonValue, model_validator

from .base import ContractModel, NonNegativeDecimal, PositiveDecimal, ShortText, Slug, UtcDatetime

ModelRole = Literal[
    "NEWS_TRIAGE",
    "MARKET_SCAN",
    "TRADE_DECISION",
    "POSITION_MANAGEMENT",
    "PERIODIC_REVIEW",
    "RESEARCH",
    "CONVERSATION",
    "EVALUATION",
]
DataClass = Literal["PUBLIC_MARKET", "EXTERNAL_NEWS", "INTERNAL_STRATEGY", "ACCOUNT_STATE", "OWNER_CONVERSATION"]
ModelRef = Annotated[str, Field(pattern=r"^[a-z0-9\-]+/[A-Za-z0-9._:\-]+$")]  # fournisseur/modèle


class ModelRegistryEntry(ContractModel):
    model_ref: ModelRef
    provider: Slug
    kind: Literal["LLM", "ML", "STATISTICAL"]
    endpoint_family: Literal["anthropic", "openai_compatible", "google", "local", "internal"]
    status: Literal["CANDIDATE", "SHADOW", "ACTIVE", "RETIRED"]
    allowed_roles: Annotated[tuple[ModelRole, ...], Field(min_length=1)]
    allowed_data_classes: Annotated[tuple[DataClass, ...], Field(min_length=1)]
    price_input_per_mtok_usd: NonNegativeDecimal = Decimal("0")
    price_output_per_mtok_usd: NonNegativeDecimal = Decimal("0")
    max_context_tokens: Annotated[int, Field(gt=0)] | None = None
    knowledge_cutoff: date | None = None  # interdit d'évaluer le modèle sur des données antérieures
    monthly_budget_usd: NonNegativeDecimal = Decimal("0")
    secret_ref: Annotated[str, Field(pattern=r"^[a-z0-9_.\-]+$")] | None = None  # nom d'entrée, jamais la clé
    notes: ShortText = ""


class ChatMessage(ContractModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: Annotated[str, Field(max_length=200_000)]
    untrusted: bool = False  # contenu externe : à présenter comme donnée, jamais comme instruction


class ModelRequest(ContractModel):
    request_id: UUID
    created_at: UtcDatetime
    role: ModelRole
    purpose: ShortText
    model_ref: ModelRef | None = None  # None : le routeur choisit selon le registre et les mesures
    messages: Annotated[tuple[ChatMessage, ...], Field(min_length=1)]
    data_classes: Annotated[tuple[DataClass, ...], Field(min_length=1)]
    response_json_schema: dict[str, JsonValue] | None = None
    max_output_tokens: Annotated[int, Field(gt=0, le=64_000)]
    temperature: Annotated[Decimal, Field(ge=0, le=2)] = Decimal("0")
    timeout_seconds: Annotated[int, Field(gt=0, le=600)] = 60
    budget_usd_max: PositiveDecimal
    correlation_id: Annotated[str, Field(max_length=80)] | None = None
    shadow: bool = False  # requête de comparaison : son résultat n'influence aucun ordre

    @model_validator(mode="after")
    def _coherence(self) -> ModelRequest:
        if any(m.untrusted and m.role == "system" for m in self.messages):
            raise ValueError("un contenu externe ne peut pas être un message système")
        return self


class ModelResponse(ContractModel):
    request_id: UUID
    model_ref: ModelRef
    provider: Slug
    created_at: UtcDatetime
    content: Annotated[str, Field(max_length=200_000)]
    parsed: dict[str, JsonValue] | None = None
    schema_valid: bool | None = None
    input_tokens: Annotated[int, Field(ge=0)]
    output_tokens: Annotated[int, Field(ge=0)]
    cost_usd: NonNegativeDecimal
    latency_ms: Annotated[int, Field(ge=0)]
    finish_reason: Annotated[str, Field(max_length=40)]
