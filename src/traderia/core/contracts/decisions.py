"""Mémoire décisionnelle de l'AI Trader (brouillon v0, gel avant le 3.6).

``AgentDecision`` est écrite au moment de la décision, une seule fois, et n'est jamais modifiée. Ce qui arrive ensuite
(décisions du contrôle, exécution, résultat) est ajouté par des ``DecisionOutcome`` en ajout seul : une information
acquise après coup ne peut ni justifier la décision, ni entrer dans un rejeu de cet instant. Chaque décision cite les
modèles utilisés avec leur date de connaissance et l'instant simulé, pour auditer après coup toute contamination
temporelle. Aucun secret, aucun identifiant de courtier.
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from .base import (
    AccountRef,
    ContractModel,
    FiniteDecimal,
    LongText,
    Probability,
    Sha256Hex,
    ShortText,
    Slug,
    Symbol,
    UtcDatetime,
    Version,
)
from .enums import Approach, DataOrigin, Side, StrategyHorizon, TradingMode
from .intelligence import KnowledgeRef
from .lab import weakest_origin
from .models import ModelRef, ProviderModelId, TemporalGuarantee
from .orders import CheckResult

DecisionAction = Literal[
    "OPEN",  # une ou plusieurs intentions d'ouverture
    "MANAGE",  # une ou plusieurs intentions de gestion
    "ABSTAIN",  # aucune intervention : conditions défavorables, information insuffisante ou réponse invalide
    "ESCALATE",  # aucune intervention et demande d'intervention humaine
]


class ConsideredOption(ContractModel):
    """Option examinée : stratégie, horizon et instrument, retenue ou écartée avec son motif."""

    option_id: Slug
    strategy_id: Slug | None = None  # None : idée hors bibliothèque (ADR 0031)
    strategy_version: Version | None = None
    horizon: StrategyHorizon | None = None
    symbol: Symbol | None = None
    side: Side | None = None
    estimated_win_probability: Probability | None = None
    expected_r: FiniteDecimal | None = None
    chosen: bool
    rejection_reason: ShortText = ""

    @model_validator(mode="after")
    def _coherence(self) -> ConsideredOption:
        if not self.chosen and not self.rejection_reason:
            raise ValueError("une option écartée dit pourquoi")
        if (self.strategy_id is None) != (self.strategy_version is None):
            raise ValueError("une stratégie de bibliothèque cite sa version")
        return self


class ModelUse(ContractModel):
    """Appel de modèle qui a compté dans la décision, avec de quoi auditer l'anticipation."""

    request_id: UUID
    model_ref: ModelRef
    provider_model_id: ProviderModelId | None = None
    model_knowledge_cutoff: date | None  # None = inconnue, traitée comme postérieure
    as_of: UtcDatetime | None = None
    temporal_guarantee: TemporalGuarantee


class AgentDecision(ContractModel):
    decision_id: UUID
    decided_at: UtcDatetime
    approach: Approach  # HYBRID (B) ou AGENT (C)
    experiment_id: Slug
    account_ref: AccountRef
    mode: TradingMode
    action: DecisionAction
    as_of: UtcDatetime | None = None  # instant simulé d'un rejeu ; absent en direct
    snapshot_id: UUID
    snapshot_sha256: Sha256Hex
    regime_state_ids: tuple[UUID, ...] = ()
    knowledge_refs: tuple[KnowledgeRef, ...] = ()
    options: Annotated[tuple[ConsideredOption, ...], Field(max_length=50)] = ()
    intent_ids: Annotated[tuple[UUID, ...], Field(max_length=10)] = ()
    uncertainties: Annotated[tuple[ShortText, ...], Field(max_length=30)] = ()
    rationale: LongText
    escalation_reason: ShortText = ""
    models: Annotated[tuple[ModelUse, ...], Field(max_length=20)] = ()
    prompt_version: Version
    config_sha256: Sha256Hex
    input_origins: Annotated[tuple[DataOrigin, ...], Field(min_length=1)]

    @property
    def data_origin(self) -> DataOrigin:
        return weakest_origin(self.input_origins)

    @property
    def exploration_only(self) -> bool:
        """Un modèle a pu connaître la suite : la décision ne fonde aucune confirmation ``MARKET``."""
        return any(m.temporal_guarantee == "LOOKAHEAD_POSSIBLE" for m in self.models)

    @model_validator(mode="after")
    def _coherence(self) -> AgentDecision:
        if self.approach not in {Approach.HYBRID, Approach.AGENT}:
            raise ValueError("la mémoire décisionnelle sert les approches hybride et agent")
        acts = self.action in {"OPEN", "MANAGE"}
        if acts != bool(self.intent_ids):
            raise ValueError("une décision d'agir cite ses intentions ; une abstention n'en émet aucune")
        if self.action == "OPEN" and not any(o.chosen for o in self.options):
            raise ValueError("une ouverture cite l'option retenue")
        if self.action in {"ABSTAIN", "ESCALATE"} and any(o.chosen for o in self.options):
            raise ValueError("une abstention ne retient aucune option")
        if (self.action == "ESCALATE") != bool(self.escalation_reason):
            raise ValueError("escalation_reason accompagne exactement une demande d'intervention humaine")
        if self.as_of is not None and self.as_of > self.decided_at:
            raise ValueError("as_of ne suit pas la décision")
        if len(set(self.intent_ids)) != len(self.intent_ids):
            raise ValueError("intention en double")
        return self


OutcomeKind = Literal["CONTROL_DECISION", "EXECUTION", "TRADE_RESULT", "EXPIRED", "NOTE"]


class DecisionOutcome(ContractModel):
    """Suite constatée d'une décision, en ajout seul. Les motifs de refus (``check_results``) sont ceux des propres
    intentions de l'agent (D1) ; aucune commande, aucun mandat, aucun certificat."""

    outcome_id: UUID
    decision_id: UUID
    recorded_at: UtcDatetime
    kind: OutcomeKind
    intent_id: UUID | None = None
    control_status: Literal["ACCEPTED", "REFUSED"] | None = None
    check_results: Annotated[tuple[CheckResult, ...], Field(max_length=50)] = ()
    trade_id: UUID | None = None
    net_r: FiniteDecimal | None = None
    net_profit: FiniteDecimal | None = None
    data_origin: DataOrigin
    note: ShortText = ""

    @model_validator(mode="after")
    def _coherence(self) -> DecisionOutcome:
        if self.kind == "CONTROL_DECISION":
            if self.intent_id is None or self.control_status is None:
                raise ValueError("une décision du contrôle nomme l'intention et son statut")
            if self.control_status == "REFUSED" and all(c.passed for c in self.check_results):
                raise ValueError("un refus cite au moins une règle non satisfaite")
        elif self.control_status is not None or self.check_results:
            raise ValueError("statut et motifs du contrôle seulement pour une décision du contrôle")
        if self.kind == "TRADE_RESULT" and (self.trade_id is None or self.net_profit is None):
            raise ValueError("un résultat de trade nomme le trade et son résultat net")
        return self
