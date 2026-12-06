"""AI Research Lab : registre d'expériences préenregistrées, bibliothèque de stratégies, connaissances
(brouillon v0, à figer au début du lot 2).

Toute expérience est enregistrée avant d'être lancée, avec sa famille de tests (pour la correction des tests
multiples) et ses critères. Les échecs restent au registre.
"""

from __future__ import annotations

from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, JsonValue, model_validator

from .base import ContractModel, LongText, ShortText, Slug, UtcDatetime
from .enums import Approach, DataOrigin, StrategyHorizon, ValidationStatus

Version = Annotated[str, Field(pattern=r"^\d+\.\d+\.\d+$")]


class ExperimentSpec(ContractModel):
    experiment_id: UUID
    registered_at: UtcDatetime
    registered_by: Literal["LAB_AGENT", "OWNER", "SYSTEM"]
    title: Annotated[str, Field(max_length=200)]
    hypothesis: LongText
    family: Slug  # famille de tests pour Holm ou Benjamini-Hochberg
    kind: Literal[
        "STRATEGY_BACKTEST",
        "STRATEGY_FORWARD",
        "EVENT_STUDY",
        "REGIME",
        "SOURCE_CONTRIBUTION",
        "MODEL_COMPARISON",
        "DECAY_CHECK",
        "MISSED_OPPORTUNITIES",
        "TRADE_POSTMORTEM",
        "OTHER",
    ]
    strategy_id: Slug | None = None
    strategy_version: Version | None = None
    model_refs: tuple[Annotated[str, Field(max_length=120)], ...] = ()
    data_origins: Annotated[tuple[DataOrigin, ...], Field(min_length=1)]
    sample_description: LongText
    metrics: Annotated[tuple[Slug, ...], Field(min_length=1)]
    min_sample: Annotated[int, Field(ge=1)]
    alpha: Annotated[float, Field(gt=0, le=0.2)]
    success_criteria: LongText
    failure_criteria: LongText
    futility_rule: ShortText
    spec_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")] | None = None


class ExperimentResult(ContractModel):
    experiment_id: UUID
    completed_at: UtcDatetime
    status: Literal["COMPLETED", "ABORTED", "FUTILE"]
    n_observations: Annotated[int, Field(ge=0)]
    metrics: dict[str, JsonValue]
    p_value: Annotated[float, Field(ge=0, le=1)] | None = None
    adjusted_p_value: Annotated[float, Field(ge=0, le=1)] | None = None
    decision: Literal["SUPPORTED", "NOT_SUPPORTED", "INCONCLUSIVE"]
    data_origins: Annotated[tuple[DataOrigin, ...], Field(min_length=1)]
    artifacts: tuple[Annotated[str, Field(max_length=300)], ...] = ()
    notes: LongText = ""

    @model_validator(mode="after")
    def _coherence(self) -> ExperimentResult:
        if self.decision == "SUPPORTED" and self.status != "COMPLETED":
            raise ValueError("seule une expérience menée à terme peut conclure")
        return self


class StrategySpec(ContractModel):
    strategy_id: Slug
    version: Version
    approach: Approach
    status: ValidationStatus
    description: LongText
    parameters: dict[str, JsonValue]
    universe_rule: ShortText
    entry_rules: LongText
    exit_rules: LongText
    horizon: StrategyHorizon
    typical_holding: ShortText  # par exemple « quelques minutes », « intrajournalier », « 5 à 40 jours »
    weekend_holding: bool = False  # une fin de semaine ou de cycle ne ferme jamais une position d'elle-même
    created_at: UtcDatetime
    created_by: Literal["LAB_AGENT", "OWNER", "DEVELOPER"]
    parent_version: Version | None = None
    code_ref: Annotated[str, Field(pattern=r"^[0-9a-f]{7,40}$")] | None = None  # commit git
    evidence_experiment_ids: tuple[UUID, ...] = ()


class KnowledgeEntry(ContractModel):
    """Connaissance acquise, toujours rattachée à ses preuves et à leur provenance."""

    knowledge_id: UUID
    statement: LongText
    status: Literal["HYPOTHESIS", "SUPPORTED", "REFUTED", "DECAYED"]
    confidence: Annotated[float, Field(ge=0, le=1)]
    scope: ShortText
    evidence_experiment_ids: tuple[UUID, ...] = ()
    evidence_source_items: tuple[UUID, ...] = ()
    data_origins: tuple[DataOrigin, ...] = ()
    created_at: UtcDatetime
    updated_at: UtcDatetime

    @model_validator(mode="after")
    def _coherence(self) -> KnowledgeEntry:
        if self.status in ("SUPPORTED", "REFUTED") and not self.evidence_experiment_ids:
            raise ValueError("une connaissance confirmée ou réfutée cite ses expériences")
        return self
