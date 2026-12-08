"""Enregistrements financiers normalisés, tirés des contenus en quarantaine (brouillons v0, ADR 0038).

Ils seront figés au plus tard avant le jalon 3.6. Chaque enregistrement dérive d'un ``SourceItem`` et en garde la
provenance : source, ``data_origin``, mode d'acquisition, instant de disponibilité et sa preuve, révision. Un
enregistrement reste une **donnée non fiable** : il ne porte aucune consigne, et son usage pour une décision de
trading relève du port des droits du jalon 3.3.

Règle d'anticipation, commune à tous : un enregistrement n'est jamais disponible avant l'événement qu'il décrit. Une
publication n'est pas connue avant d'avoir eu lieu, un dépôt avant sa date de dépôt, un millésime avant sa date. Une
disponibilité fondée sur la seule affirmation du fournisseur (``PROVIDER_CLAIM``) n'est jamais confirmatoire.

``EconomicEvent`` est distinct de ``CalendarEvent`` (figé, réservé au calendrier MetaTrader du gardien).
"""

from __future__ import annotations

from datetime import date
from typing import Annotated, Literal
from uuid import UUID

from pydantic import Field, model_validator

from .base import ContractModel, FiniteDecimal, Probability, ShortText, Slug, Symbol, UtcDatetime
from .enums import DataOrigin
from .sources import Acquisition, AvailabilityBasis

SeriesId = Annotated[str, Field(pattern=r"^[a-z0-9]+:[A-Za-z0-9_./\-]{1,200}$")]  # « fred:GDPC1 », « dbnomics:… »
Frequency = Literal["DAILY", "WEEKLY", "MONTHLY", "QUARTERLY", "SEMIANNUAL", "ANNUAL", "OTHER"]
Cik = Annotated[str, Field(pattern=r"^\d{10}$")]
Accession = Annotated[str, Field(pattern=r"^\d{10}-\d{2}-\d{6}$")]
RegionCode = Annotated[str, Field(pattern=r"^[A-Z]{2}$")]  # ISO 3166-1 alpha-2, ou « EA »/« EU » pour les zones


class NormalizedProvenance(ContractModel):
    """Provenance d'un enregistrement normalisé : celle du ``SourceItem`` dont il dérive."""

    source_item_id: UUID
    source_id: Slug
    data_origin: DataOrigin
    acquisition: Acquisition
    available_at: UtcDatetime
    availability_basis: AvailabilityBasis
    revision: Annotated[int, Field(ge=1)] = 1
    supersedes: UUID | None = None  # SourceItem de la révision précédente (celle que celui-ci remplace)
    untrusted: Literal[True] = True

    @property
    def confirmatory_timing(self) -> bool:
        return self.availability_basis != "PROVIDER_CLAIM"

    @model_validator(mode="after")
    def _coherence(self) -> NormalizedProvenance:
        if self.data_origin in {DataOrigin.XM_DEMO, DataOrigin.XM_REAL}:
            raise ValueError("une source externe n'est jamais une observation XM")
        if (self.acquisition == "SIMULATED") != (self.data_origin is DataOrigin.SIMULATED):
            raise ValueError("une acquisition simulée a une provenance SIMULATED, et réciproquement")
        if (self.acquisition == "LIVE") != (self.availability_basis == "OBSERVED_FETCH"):
            raise ValueError("seule une collecte en direct prouve la disponibilité par la collecte")
        if (self.revision > 1) != (self.supersedes is not None):
            raise ValueError("une révision ultérieure cite la précédente, et seulement elle")
        return self


class MacroObservation(ContractModel):
    """Valeur d'une série macroéconomique pour une période, telle que connue dans un millésime."""

    record_id: UUID
    provenance: NormalizedProvenance
    series_id: SeriesId
    period: date  # début de la période observée
    frequency: Frequency
    value: FiniteDecimal | None  # None : valeur manquante chez la source (marqueur propre à chaque source)
    unit: ShortText = ""
    vintage: date | None = None  # début de validité de la valeur (ALFRED : realtime_start)
    vintage_end: date | None = None  # fin de validité, incluse ; None : toujours en vigueur

    @model_validator(mode="after")
    def _coherence(self) -> MacroObservation:
        basis = self.provenance.availability_basis
        if basis == "OFFICIAL_VINTAGE" and self.vintage is None:
            raise ValueError("une disponibilité par millésime nomme le millésime")
        if self.vintage is not None:
            if self.period > self.vintage:
                raise ValueError("une période n'est pas publiée avant d'avoir commencé")
            if self.provenance.available_at.date() < self.vintage:
                raise ValueError("une valeur n'est pas disponible avant son millésime")
        if self.vintage_end is not None and (self.vintage is None or self.vintage_end < self.vintage):
            raise ValueError("fin de millésime sans début, ou antérieure au début")
        return self


EconomicEventStage = Literal["SCHEDULED", "ACTUAL", "REVISED", "CANCELLED"]


class EconomicEvent(ContractModel):
    """Publication économique d'un producteur officiel ou d'un calendrier externe : prévue, publiée, révisée."""

    record_id: UUID
    provenance: NormalizedProvenance
    event_ref: Annotated[str, Field(min_length=1, max_length=120)]  # identifiant stable chez la source
    region: RegionCode
    name: Annotated[str, Field(min_length=1, max_length=200)]
    scheduled_at: UtcDatetime
    importance: Literal["LOW", "MEDIUM", "HIGH"] | None = None
    stage: EconomicEventStage
    forecast: FiniteDecimal | None = None
    previous: FiniteDecimal | None = None
    actual: FiniteDecimal | None = None
    unit: ShortText = ""

    @model_validator(mode="after")
    def _coherence(self) -> EconomicEvent:
        if self.stage in {"SCHEDULED", "CANCELLED"} and self.actual is not None:
            raise ValueError("une publication prévue ou annulée n'a pas de valeur réelle")
        if self.stage in {"ACTUAL", "REVISED"}:
            if self.actual is None:
                raise ValueError("une publication publiée ou révisée porte sa valeur réelle")
            if self.provenance.available_at < self.scheduled_at:
                raise ValueError("une valeur réelle n'est pas disponible avant l'heure de publication")
        if self.stage == "REVISED" and self.provenance.revision == 1:
            raise ValueError("une révision succède à une publication")
        return self


class FundamentalFact(ContractModel):
    """Fait comptable XBRL d'un dépôt (SEC EDGAR) : société, concept, période, valeur, dépôt."""

    record_id: UUID
    provenance: NormalizedProvenance
    cik: Cik
    entity_name: Annotated[str, Field(min_length=1, max_length=200)]
    taxonomy: Literal["us-gaap", "ifrs-full", "dei", "srt"]
    concept: Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9]{0,199}$")]
    unit: Annotated[str, Field(pattern=r"^[A-Za-z0-9\-/]{1,40}$")]  # « USD », « shares », « USD-per-shares »
    period_start: date | None = None  # None : valeur instantanée
    period_end: date
    value: FiniteDecimal
    form: Annotated[str, Field(min_length=1, max_length=20)]
    accession: Accession
    filed: date
    fiscal_year: Annotated[int, Field(ge=1900, le=2200)] | None = None
    fiscal_period: Literal["FY", "Q1", "Q2", "Q3", "Q4", "H1", "H2"] | None = None

    @model_validator(mode="after")
    def _coherence(self) -> FundamentalFact:
        if self.period_start is not None and self.period_start > self.period_end:
            raise ValueError("période inversée")
        if self.provenance.available_at.date() < self.filed:
            raise ValueError("un fait n'est pas disponible avant son dépôt")
        return self


PositioningKind = Literal["COT_LEGACY_FUTURES", "COT_LEGACY_COMBINED", "COT_DISAGGREGATED", "COT_TFF"]


class PositioningReport(ContractModel):
    """Positionnement publié par un régulateur (CFTC, Commitments of Traders) pour un marché et une date."""

    record_id: UUID
    provenance: NormalizedProvenance
    report_kind: PositioningKind
    market_code: Annotated[str, Field(pattern=r"^[0-9A-Z+]{1,12}$")]
    market_name: Annotated[str, Field(min_length=1, max_length=200)]
    as_of: date  # date des positions (le mardi, en général)
    scheduled_release_at: UtcDatetime  # publication annoncée par le régulateur
    open_interest: Annotated[int, Field(ge=0)]
    noncommercial_long: Annotated[int, Field(ge=0)]
    noncommercial_short: Annotated[int, Field(ge=0)]
    commercial_long: Annotated[int, Field(ge=0)]
    commercial_short: Annotated[int, Field(ge=0)]

    @model_validator(mode="after")
    def _coherence(self) -> PositioningReport:
        if self.scheduled_release_at.date() <= self.as_of:
            raise ValueError("un rapport est publié après la date de ses positions")
        if self.provenance.available_at < self.scheduled_release_at:
            raise ValueError("un rapport n'est pas disponible avant sa publication")
        sides = (self.noncommercial_long, self.noncommercial_short, self.commercial_long, self.commercial_short)
        if any(side > self.open_interest for side in sides):
            raise ValueError("une position dépasse l'intérêt ouvert")
        return self


class SentimentReading(ContractModel):
    """Part des positions acheteuses d'un échantillon de particuliers ou d'un indicateur, à un instant."""

    record_id: UUID
    provenance: NormalizedProvenance
    subject: Symbol
    measured_at: UtcDatetime
    long_fraction: Probability
    short_fraction: Probability | None = None
    sample_size: Annotated[int, Field(ge=0)] | None = None
    method: ShortText = ""

    @model_validator(mode="after")
    def _coherence(self) -> SentimentReading:
        if self.short_fraction is not None and self.long_fraction + self.short_fraction > 1:
            raise ValueError("parts acheteuse et vendeuse au-delà de 1")
        if self.provenance.available_at < self.measured_at:
            raise ValueError("une mesure n'est pas disponible avant d'avoir été faite")
        return self
