"""Vue consolidée des expériences de trading et des coûts du projet (ADR 0030, REFERENCE §20.1). Brouillon v0.

Chaque expérience (trader A déterministe, B hybride, C agent) tourne sur son propre compte, avec son propre mandat,
son capital virtuel de référence et son propre budget de perte : la perte d'une expérience ne réduit jamais le capital
ni le budget d'une autre. La vue consolidée **additionne pour informer**, elle ne mutualise rien et ne déclenche
aucune action.

Coûts : un coût **direct** (``EXPERIMENT``) appartient à une seule expérience (appels d'IA de l'agent C, par exemple) ;
un coût **partagé** (``SHARED`` : VPS, sauvegardes, données communes) n'est attribué à aucune et n'est compté qu'une
fois, au niveau du projet ; un coût du **laboratoire** (``LAB_EXPERIMENT``) nomme son expérience de recherche et
compte aussi au niveau du projet. Total des coûts = directs + laboratoire + partagés, chaque écriture une seule fois.
Les coûts de transaction (spread, commissions, swaps, glissement) restent dans le résultat de trading de chaque
expérience et ne sont pas repris ici.

Campagnes (ADR 0031) : une **comparaison contrôlée** met A, B et C dans des conditions identiques (mandats égaux hors
approche, compte et stratégie propre) ; une **recherche libre** expérimente d'autres configurations sur des comptes
isolés. Les résultats d'une campagne ne sont jamais mélangés avec ceux d'une autre : un rapport consolidé porte sur une
seule campagne, donc un seul mode.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Annotated
from uuid import UUID

from pydantic import Field, model_validator

from .base import (
    AccountRef,
    ContractModel,
    FiniteDecimal,
    NonNegativeDecimal,
    PositiveDecimal,
    Sha256Hex,
    ShortText,
    Slug,
    UtcDatetime,
    Version,
)
from .control import Mandate
from .enums import Approach, DataOrigin


class CostCategory(StrEnum):
    """Postes de fonctionnement de REFERENCE §20.1 (hors coûts de transaction, déjà dans les résultats de trading)."""

    SUBSCRIPTION = "SUBSCRIPTION"  # données et sources
    AI_MODEL = "AI_MODEL"  # passerelle de modèles : jetons, appels
    INFRASTRUCTURE = "INFRASTRUCTURE"  # VPS, sauvegardes, supervision, réseau


class ExperimentMode(StrEnum):
    CONTROLLED_COMPARISON = "CONTROLLED_COMPARISON"  # A, B, C dans des conditions identiques
    FREE_RESEARCH = "FREE_RESEARCH"  # configurations libres, comptes isolés, résultats jamais mélangés


COMPARED_APPROACHES: tuple[Approach, ...] = (Approach.DETERMINISTIC, Approach.HYBRID, Approach.AGENT)

MANDATE_FIELDS_FREE_IN_COMPARISON = frozenset(
    {
        "mandate_id",
        "version",
        "supersedes_version",
        "issued_at",
        "account_refs",
        "allowed_approaches",
        "allowed_strategies",
        "qualification_certificate_ids",
    }
)
"""Champs d'un mandat qui peuvent différer dans une comparaison contrôlée : identité, compte, approche et stratégies
propres. Tout le reste (capital, budget, limites de risque, marge, positions, exposition, univers, détention, horaires,
cycle, objectifs, dimensionnement, reporting, gardien, validité) doit être identique."""


def mandate_comparability_differences(mandates: Sequence[Mandate]) -> tuple[str, ...]:
    """Champs qui empêchent une comparaison contrôlée entre ces mandats (vide = conditions identiques)."""
    if len(mandates) < 2:
        return ()
    dumps = [m.model_dump(mode="json", exclude=set(MANDATE_FIELDS_FREE_IN_COMPARISON)) for m in mandates]
    return tuple(sorted(k for k in dumps[0] if any(d[k] != dumps[0][k] for d in dumps[1:])))


class CampaignParticipant(ContractModel):
    """Un trader d'une campagne : approche, compte, mandat exact et empreinte de sa configuration (traçabilité)."""

    participant_id: Slug  # trader-a, trader-b, trader-c, lab-xxx
    approach: Approach
    account_ref: AccountRef
    mandate_id: Slug
    mandate_version: Annotated[int, Field(ge=1)]
    config_sha256: Sha256Hex | None = None  # stratégie ou configuration de l'agent, figée pour la campagne


class ExperimentCampaign(ContractModel):
    """Campagne d'expérimentation en démo : mode, période, conditions communes et participants, versionnée."""

    campaign_id: Slug
    version: Annotated[int, Field(ge=1)]
    mode: ExperimentMode
    title: ShortText
    starts_at: UtcDatetime
    ends_at: UtcDatetime | None = None
    account_type: Slug  # type de compte XM commun, par exemple ultra-low-micro
    cost_model_version: Version  # hypothèses de coûts d'exécution communes
    evaluation_windows_sha256: Sha256Hex  # fenêtres d'évaluation communes (config/control/evaluation_windows.yaml)
    participants: Annotated[tuple[CampaignParticipant, ...], Field(min_length=1)]
    data_origin: DataOrigin = DataOrigin.XM_DEMO

    @model_validator(mode="after")
    def _coherence(self) -> ExperimentCampaign:
        if self.ends_at is not None and self.ends_at <= self.starts_at:
            raise ValueError("ends_at doit suivre starts_at")
        if self.data_origin is not DataOrigin.XM_DEMO:
            raise ValueError("une campagne d'expérimentation se déroule en démo")
        ids = [p.participant_id for p in self.participants]
        accounts = [p.account_ref for p in self.participants]
        if len(ids) != len(set(ids)) or len(accounts) != len(set(accounts)):
            raise ValueError("chaque participant a son identifiant et son propre compte")
        approaches = [p.approach for p in self.participants]
        if Approach.ACCEPTANCE_TEST in approaches:
            raise ValueError("les ordres de recette ne participent à aucune campagne")
        if self.mode is ExperimentMode.CONTROLLED_COMPARISON and sorted(approaches) != sorted(COMPARED_APPROACHES):
            raise ValueError("une comparaison contrôlée réunit exactement A (déterministe), B (hybride) et C (agent)")
        return self

    def overlaps(self, other: ExperimentCampaign) -> bool:
        far = datetime.max.replace(tzinfo=UTC)
        return self.starts_at < (other.ends_at or far) and other.starts_at < (self.ends_at or far)


def campaign_refusals(campaigns: Sequence[ExperimentCampaign], mandates: Sequence[Mandate]) -> tuple[str, ...]:
    """Motifs de refus d'un ensemble de campagnes (vide = admis) : isolement des comptes entre campagnes simultanées,
    mandats cités présents et cohérents, conditions identiques dans une comparaison contrôlée."""
    reasons: list[str] = []
    by_key = {(m.mandate_id, m.version): m for m in mandates}
    for i, a in enumerate(campaigns):
        for b in campaigns[i + 1 :]:
            shared = {p.account_ref for p in a.participants} & {p.account_ref for p in b.participants}
            if shared and a.overlaps(b):
                reasons.append(f"comptes partagés entre campagnes simultanées : {a.campaign_id} et {b.campaign_id}")
        cited: list[Mandate] = []
        for p in a.participants:
            m = by_key.get((p.mandate_id, p.mandate_version))
            if m is None:
                reasons.append(f"{a.campaign_id} : mandat {p.mandate_id} v{p.mandate_version} introuvable")
                continue
            if m.account_refs != (p.account_ref,) or m.allowed_approaches != (p.approach,):
                reasons.append(f"{a.campaign_id} : le mandat {p.mandate_id} ne vise pas ce compte ou cette approche")
            cited.append(m)
        if a.mode is ExperimentMode.CONTROLLED_COMPARISON:
            diff = mandate_comparability_differences(cited)
            if diff:
                reasons.append(f"{a.campaign_id} : conditions différentes ({', '.join(diff)})")
    return tuple(reasons)


class CostScope(StrEnum):
    EXPERIMENT = "EXPERIMENT"  # coût direct d'une seule expérience de trading
    LAB_EXPERIMENT = "LAB_EXPERIMENT"  # coût d'une expérience du laboratoire (ExperimentSpec), compté au projet
    SHARED = "SHARED"  # coût commun, compté une seule fois au niveau du projet


class CostEntry(ContractModel):
    """Coût de fonctionnement constaté (facture) ou estimé, sur une période (figé en v1, ADR 0037).

    La passerelle de modèles écrit une entrée ``AI_MODEL`` par tentative facturée ou à facturation incertaine
    (``model_call_id``), de période égale à la durée de l'appel. Ces coûts restent séparés du résultat de trading et ne
    touchent jamais le capital de référence ni le budget de perte d'une expérience."""

    cost_id: UUID
    category: CostCategory
    scope: CostScope
    experiment_id: Slug | None = None  # expérience de trading : obligatoire pour EXPERIMENT, interdit sinon
    lab_experiment_id: UUID | None = None  # ExperimentSpec du laboratoire : obligatoire pour LAB_EXPERIMENT
    model_call_id: UUID | None = None  # ModelCallRecord.call_id, pour un coût de la passerelle de modèles
    period_start: UtcDatetime
    period_end: UtcDatetime
    amount_usd: PositiveDecimal
    estimated: bool = False  # une estimation est signalée comme telle dans les rapports
    source: ShortText  # fournisseur, facture ou compteur de la passerelle de modèles

    @model_validator(mode="after")
    def _coherence(self) -> CostEntry:
        if self.period_end < self.period_start:
            raise ValueError("period_end ne précède pas period_start")
        if (self.scope is CostScope.EXPERIMENT) != (self.experiment_id is not None):
            raise ValueError("un coût direct nomme son expérience ; un coût partagé n'en nomme aucune")
        if (self.scope is CostScope.LAB_EXPERIMENT) != (self.lab_experiment_id is not None):
            raise ValueError("un coût du laboratoire nomme son expérience (lab_experiment_id), et lui seul")
        if self.model_call_id is not None and self.category is not CostCategory.AI_MODEL:
            raise ValueError("model_call_id ne vise qu'un coût de modèle d'IA")
        return self


class TradingExperimentResult(ContractModel):
    """Résultat d'une expérience sur la période, tiré de son registre (``MandateLedgerState``, ``CycleClosure``)."""

    experiment_id: Slug  # participant : par exemple trader-a, trader-b, trader-c
    campaign_id: Slug
    mode: ExperimentMode
    approach: Approach
    mandate_id: Slug
    account_ref: AccountRef
    capital_reference: PositiveDecimal
    trading_result: FiniteDecimal  # réalisé + commissions + swaps + frais + variation du latent, sur la période
    unrealized_end: FiniteDecimal
    max_drawdown: NonNegativeDecimal
    loss_budget_total: PositiveDecimal | None = None
    loss_budget_consumed: NonNegativeDecimal
    trades: Annotated[int, Field(ge=0)]
    direct_costs_usd: NonNegativeDecimal = Decimal("0")  # somme de ses CostEntry EXPERIMENT, recalculée et vérifiée
    data_origin: DataOrigin

    @property
    def result_after_direct_costs(self) -> Decimal:
        """Base de la comparaison entre approches : les coûts partagés, communs à toutes, n'y entrent pas."""
        return self.trading_result - self.direct_costs_usd


class PortfolioReport(ContractModel):
    """Rapport consolidé d'une période : résultats par expérience, coûts directs et partagés, résultat net du projet.

    Il ne mélange jamais les provenances : toutes les expériences d'un rapport ont la même ``data_origin`` (une
    expérience de démo n'est jamais additionnée à un compte réel)."""

    report_id: UUID
    generated_at: UtcDatetime
    period_start: UtcDatetime
    period_end: UtcDatetime
    experiments: Annotated[tuple[TradingExperimentResult, ...], Field(min_length=1)]
    costs: tuple[CostEntry, ...] = ()

    @property
    def data_origin(self) -> DataOrigin:
        return self.experiments[0].data_origin

    @property
    def campaign_id(self) -> str:
        return self.experiments[0].campaign_id

    @property
    def mode(self) -> ExperimentMode:
        return self.experiments[0].mode

    @property
    def trading_result(self) -> Decimal:
        return sum((e.trading_result for e in self.experiments), Decimal("0"))

    @property
    def direct_costs(self) -> Decimal:
        return sum((c.amount_usd for c in self.costs if c.scope is CostScope.EXPERIMENT), Decimal("0"))

    @property
    def shared_costs(self) -> Decimal:
        return sum((c.amount_usd for c in self.costs if c.scope is CostScope.SHARED), Decimal("0"))

    @property
    def lab_costs(self) -> Decimal:
        return sum((c.amount_usd for c in self.costs if c.scope is CostScope.LAB_EXPERIMENT), Decimal("0"))

    @property
    def total_costs(self) -> Decimal:
        """Chaque écriture de coût une seule fois : directs + laboratoire + partagés."""
        return sum((c.amount_usd for c in self.costs), Decimal("0"))

    @property
    def net_project_result(self) -> Decimal:
        return self.trading_result - self.total_costs

    def costs_by_category(self) -> dict[CostCategory, Decimal]:
        totals = dict.fromkeys(CostCategory, Decimal("0"))
        for c in self.costs:
            totals[c.category] += c.amount_usd
        return totals

    @model_validator(mode="after")
    def _coherence(self) -> PortfolioReport:
        if not self.period_start < self.period_end <= self.generated_at:
            raise ValueError("ordre attendu : début < fin de période <= génération")
        ids = [e.experiment_id for e in self.experiments]
        if len(ids) != len(set(ids)):
            raise ValueError("une expérience n'apparaît qu'une fois")
        accounts = [e.account_ref for e in self.experiments]
        if len(accounts) != len(set(accounts)):
            raise ValueError("chaque expérience a son propre compte")
        if len({e.data_origin for e in self.experiments}) != 1:
            raise ValueError("un rapport consolidé ne mélange pas les provenances")
        if len({(e.campaign_id, e.mode) for e in self.experiments}) != 1:
            raise ValueError("un rapport consolidé porte sur une seule campagne : jamais de mélange des modes")
        cost_ids = [c.cost_id for c in self.costs]
        if len(cost_ids) != len(set(cost_ids)):
            raise ValueError("une écriture de coût n'est comptée qu'une fois")
        for c in self.costs:
            if c.period_start < self.period_start or c.period_end > self.period_end:
                raise ValueError("un coût est rattaché à une période incluse dans celle du rapport")
            if c.scope is CostScope.EXPERIMENT and c.experiment_id not in ids:
                raise ValueError("un coût direct vise une expérience du rapport")
        for e in self.experiments:
            direct = sum((c.amount_usd for c in self.costs if c.experiment_id == e.experiment_id), Decimal("0"))
            if e.direct_costs_usd != direct:
                raise ValueError("coûts directs d'une expérience = somme de ses écritures de coût")
        return self
