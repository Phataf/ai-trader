"""Intelligence financière : faits élémentaires et instantané vu par un décideur (brouillon v0, gel avant le 3.6).

Chaque information porte sa provenance, l'instant où elle s'est produite (``observed_at``), l'instant où elle était
connaissable (``available_at``) et sa fin de validité (``valid_until``). Un lecteur placé à t ne voit que les faits
utilisables à t (``usable_at``). L'absence, la contradiction, l'estimation et la péremption sont représentées
explicitement (``status``), jamais omises. Un fait tiré d'un contenu externe est ``untrusted`` : une donnée, jamais
une instruction.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, JsonValue, model_validator

from .base import ContractModel, Probability, ShortText, Slug, Symbol, UtcDatetime
from .enums import AssetClass, DataOrigin
from .lab import weakest_origin

FactKind = Literal[
    "TECHNICAL",
    "QUANTITATIVE",
    "FUNDAMENTAL",
    "MACRO",
    "SENTIMENT",
    "NEWS",
    "EVENT",
    "LIQUIDITY",
    "EXECUTION_COST",
    "PORTFOLIO",
    "REGIME",
    "LAB_KNOWLEDGE",
]
FactStatus = Literal[
    "OBSERVED",  # mesuré ou publié
    "ESTIMATED",  # calculé ou prévu, avec une confiance
    "MISSING",  # attendu mais absent : motif obligatoire
    "CONFLICTING",  # sources en désaccord : faits en conflit cités
    "STALE",  # connu mais trop ancien pour décider : motif obligatoire
]
SubjectScope = Literal["SYMBOL", "ASSET_CLASS", "CURRENCY", "UNIVERSE", "MARKET", "PORTFOLIO"]
RefText = Annotated[str, Field(min_length=1, max_length=120)]


class FactSubject(ContractModel):
    scope: SubjectScope
    symbol: Symbol | None = None
    asset_class: AssetClass | None = None
    currency: Annotated[str, Field(pattern=r"^[A-Z]{3}$")] | None = None
    universe: Slug | None = None

    @model_validator(mode="after")
    def _coherence(self) -> FactSubject:
        expected = {
            "SYMBOL": self.symbol,
            "ASSET_CLASS": self.asset_class,
            "CURRENCY": self.currency,
            "UNIVERSE": self.universe,
        }
        named = {k for k, v in expected.items() if v is not None}
        wanted = {self.scope} if self.scope in expected else set()
        if named != wanted:
            raise ValueError("le sujet nomme exactement l'élément de sa portée")
        return self


class IntelligenceFact(ContractModel):
    fact_id: UUID
    kind: FactKind
    subject: FactSubject
    name: Slug  # par exemple atr-14-h1, cpi-us-yoy, spread-median-1h
    status: FactStatus
    value: dict[str, JsonValue] | None = None
    summary: ShortText = ""
    observed_at: UtcDatetime  # instant de l'événement ou de la mesure (peut être futur pour un événement annoncé)
    available_at: UtcDatetime  # instant où le fait était connaissable
    valid_until: UtcDatetime
    data_origin: DataOrigin  # la plus faible des entrées
    reliability: Probability | None = None  # fiabilité de la source
    confidence: Probability | None = None  # confiance dans l'estimation
    untrusted: bool = False  # tiré d'un contenu externe
    reason: ShortText = ""
    source_refs: Annotated[tuple[RefText, ...], Field(max_length=30)] = ()
    derived_from: Annotated[tuple[UUID, ...], Field(max_length=50)] = ()
    conflicts_with: Annotated[tuple[UUID, ...], Field(max_length=20)] = ()

    def usable_at(self, instant: datetime) -> bool:
        """Connaissable à ``instant`` et encore valide : rien d'ultérieur n'entre dans une décision ni un rejeu."""
        return self.available_at <= instant < self.valid_until

    @model_validator(mode="after")
    def _coherence(self) -> IntelligenceFact:
        if self.valid_until <= self.available_at:
            raise ValueError("valid_until doit suivre available_at")
        if self.status in {"OBSERVED", "ESTIMATED"} and self.value is None:
            raise ValueError("un fait observé ou estimé porte une valeur")
        if self.status == "ESTIMATED" and self.confidence is None:
            raise ValueError("une estimation porte sa confiance")
        if self.status == "MISSING" and self.value is not None:
            raise ValueError("un fait manquant n'a pas de valeur")
        if self.status in {"MISSING", "STALE", "CONFLICTING"} and not self.reason:
            raise ValueError("une absence, une péremption ou un conflit est motivé")
        if (self.status == "CONFLICTING") != bool(self.conflicts_with):
            raise ValueError("conflicts_with accompagne exactement un fait en conflit")
        if self.kind == "NEWS" and not self.untrusted:
            raise ValueError("une actualité est toujours untrusted")
        if self.fact_id in self.derived_from or self.fact_id in self.conflicts_with:
            raise ValueError("un fait ne se cite pas lui-même")
        return self


class KnowledgeRef(ContractModel):
    knowledge_id: UUID
    revision: Annotated[int, Field(ge=1)]


class IntelligenceSnapshot(ContractModel):
    """Tout ce qu'un décideur voit à ``as_of`` : faits utilisables, états de régime et connaissances du laboratoire lus
    par ``usable_at`` et ``knowledge_as_of``, lacunes déclarées. Sa provenance est la plus faible de ses entrées."""

    snapshot_id: UUID
    as_of: UtcDatetime
    facts: Annotated[tuple[IntelligenceFact, ...], Field(max_length=2000)] = ()
    regime_state_ids: tuple[UUID, ...] = ()
    knowledge_refs: tuple[KnowledgeRef, ...] = ()
    gaps: Annotated[tuple[ShortText, ...], Field(max_length=100)] = ()
    input_origins: Annotated[tuple[DataOrigin, ...], Field(min_length=1)]

    @property
    def data_origin(self) -> DataOrigin:
        return weakest_origin(self.input_origins)

    def content_sha256(self) -> str:
        return hashlib.sha256(self.model_dump_json().encode("utf-8")).hexdigest()

    @model_validator(mode="after")
    def _coherence(self) -> IntelligenceSnapshot:
        late = [f.fact_id for f in self.facts if not f.usable_at(self.as_of)]
        if late:
            raise ValueError("anticipation : un fait n'était pas utilisable à as_of")
        missing = {f.data_origin for f in self.facts} - set(self.input_origins)
        if missing:
            raise ValueError("input_origins couvre la provenance de chaque fait")
        ids = [f.fact_id for f in self.facts]
        if len(ids) != len(set(ids)):
            raise ValueError("fait en double")
        return self
