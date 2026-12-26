"""Plan de phase de recette signé (ADR 0049 et ses amendements 1 et 2).

Document distinct du mandat et rattaché à lui, signé par le propriétaire : horizon de la phase, plafonds de demandes par
portée, budgets de perte et liste des ouvertures prévues (les « rangs »). Un rang signe des distances en points, jamais
un prix. Une version ne fait que resserrer la précédente ; une phase suivante ne relève rien de ce qui vaut pour la
campagne. Les règles d'enregistrement et d'usage vivent dans ``traderia.control.phase_plan``. Aucune valeur de plafond
n'est écrite dans le code : le plan les porte.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated, Final, Literal, get_args
from uuid import UUID

from pydantic import Field, model_validator

from .base import AccountRef, ContractModel, PositiveDecimal, Slug, Symbol, UtcDatetime
from .enums import OrderType, Side, StrategyHorizon, TradingMode

CapMeasure = Literal["TRADE_REQUESTS", "OPEN_ATTEMPTS", "OPENS", "ACCEPTANCE_ORDERS"]
CapScope = Literal["PHASE", "CAMPAIGN"]
ExpectedOutcome = Literal["EXECUTED", "BROKER_REFUSAL"]

REAL_ACCOUNT_PREFIX: Final = "xm-real-"
_CAMPAIGN_SCOPE_REQUIRED: Final[tuple[CapMeasure, ...]] = ("TRADE_REQUESTS", "OPEN_ATTEMPTS")
_ORDERED_MEASURES: Final[tuple[tuple[CapMeasure, CapMeasure], ...]] = (
    ("OPENS", "OPEN_ATTEMPTS"),
    ("OPENS", "TRADE_REQUESTS"),
    ("OPEN_ATTEMPTS", "TRADE_REQUESTS"),
    ("ACCEPTANCE_ORDERS", "TRADE_REQUESTS"),
)


class RecetteCap(ContractModel):
    measure: CapMeasure
    scope: CapScope
    limit: Annotated[int, Field(ge=1)]


class RecetteRank(ContractModel):
    """Une ouverture prévue : consommée une fois, jamais libérée (ADR 0049, § 2). Les distances se comptent en points du
    symbole depuis le prix de référence, ``ask`` à l'achat et ``bid`` à la vente (amendement 2)."""

    rank: Annotated[int, Field(ge=1)]
    symbol: Symbol
    side: Side
    order_type: Literal[OrderType.MARKET]  # tout autre type demandera une version suivante du contrat
    stop_distance_points: Annotated[int, Field(ge=1)]  # la plus longue admise
    target_distance_points: Annotated[int, Field(ge=1)] | None = None  # son absence doit aussi correspondre
    distance_tolerance_points: Annotated[int, Field(ge=1)]  # vers le plus court seulement
    close_after_seconds: Annotated[int, Field(ge=1)] | None = None  # sortie prévue : refusée sans pièce
    tightened_stop_distance_points: Annotated[int, Field(ge=1)] | None = None  # sortie prévue : refusée sans pièce
    volume_lots: PositiveDecimal  # à l'usage : égal au volume minimal du symbole
    window_start: UtcDatetime
    window_end: UtcDatetime
    estimated_stop_risk_usd: PositiveDecimal  # risque estimé au stop, coûts compris ; vérifié à l'usage
    expected_outcome: ExpectedOutcome
    note: Annotated[str, Field(min_length=1, max_length=500, pattern=r"\S")] | None = None  # jamais lue


class RecettePhasePlan(ContractModel):
    """Plan de phase de recette signé par le propriétaire, rattaché à un mandat (ADR 0049). Une version ne fait que
    resserrer la précédente."""

    plan_id: UUID
    campaign_id: Slug
    phase_id: Slug
    previous_phase_id: Slug | None = None  # None : première phase de la campagne
    horizon: Literal[StrategyHorizon.SCALP, StrategyHorizon.INTRADAY]  # gardé par toutes les versions de la phase
    version: Annotated[int, Field(ge=1)]
    supersedes_version: Annotated[int, Field(ge=1)] | None = None
    issued_at: UtcDatetime
    mandate_id: Slug
    mandate_version: Annotated[int, Field(ge=1)]  # version en vigueur à la signature
    mode: Literal[TradingMode.DEMO]  # aucun plan réel
    account_ref: AccountRef
    valid_from: UtcDatetime
    valid_until: UtcDatetime
    caps: Annotated[tuple[RecetteCap, ...], Field(min_length=4)]
    closing_reserve_requests: Annotated[int, Field(ge=1)]
    ranks: Annotated[tuple[RecetteRank, ...], Field(min_length=1)]
    phase_loss_budget_usd: PositiveDecimal  # coûts compris
    campaign_loss_budget_usd: PositiveDecimal
    max_positions: Literal[1] = 1
    max_phase_trading_days: Annotated[int, Field(ge=1)]
    max_campaign_calendar_days: Annotated[int, Field(ge=1)]

    @model_validator(mode="after")
    def _coherence(self) -> RecettePhasePlan:
        if self.account_ref.startswith(REAL_ACCOUNT_PREFIX):
            raise ValueError("aucun plan de recette sur un compte réel (ADR 0049, amendement 1)")
        _check_time(self)
        _check_caps(self)
        _check_ranks(self)
        return self


def _check_time(plan: RecettePhasePlan) -> None:
    if plan.valid_until <= plan.valid_from:
        raise ValueError("valid_until doit suivre valid_from")
    if plan.issued_at > plan.valid_until:
        raise ValueError("un plan ne peut être émis après sa fin de validité")
    if plan.valid_until - plan.valid_from > timedelta(days=plan.max_campaign_calendar_days):
        raise ValueError("la validité dépasse la durée maximale de la campagne")
    if plan.max_phase_trading_days > plan.max_campaign_calendar_days:
        raise ValueError("la phase compte plus de jours de trading que la campagne de jours calendaires")
    if (plan.version == 1) != (plan.supersedes_version is None):
        raise ValueError("seule la version 1 ne remplace aucune version")
    if plan.supersedes_version is not None and plan.supersedes_version != plan.version - 1:
        raise ValueError("une version remplace exactement la version précédente")


def _check_caps(plan: RecettePhasePlan) -> None:
    keys = [(cap.measure, cap.scope) for cap in plan.caps]
    if keys != sorted(set(keys)):
        raise ValueError("plafonds : triés par mesure puis portée, sans doublon")
    limits = {(cap.measure, cap.scope): cap.limit for cap in plan.caps}
    for measure in _CAMPAIGN_SCOPE_REQUIRED:
        if (measure, "CAMPAIGN") not in limits:
            raise ValueError(f"plafond {measure} de portée CAMPAIGN obligatoire")
    effective = effective_caps(plan)
    for measure in get_args(CapMeasure):
        if measure not in effective:
            raise ValueError(f"plafond {measure} absent")
        in_phase, in_campaign = limits.get((measure, "PHASE")), limits.get((measure, "CAMPAIGN"))
        if in_phase is not None and in_campaign is not None and in_phase > in_campaign:
            raise ValueError(f"{measure} : le plafond de phase dépasse celui de la campagne")
    _check_cap_order(limits, effective)
    if plan.closing_reserve_requests >= effective["TRADE_REQUESTS"]:
        raise ValueError("la réserve de fermeture atteint le plafond des demandes")
    if len(plan.ranks) > effective["OPEN_ATTEMPTS"]:
        raise ValueError("plus de rangs que de tentatives d'ouverture permises")


def effective_caps(plan: RecettePhasePlan) -> dict[str, int]:
    """Plus petite limite présente de chaque mesure."""
    effective: dict[str, int] = {}
    for cap in plan.caps:
        effective[cap.measure] = min(cap.limit, effective.get(cap.measure, cap.limit))
    return effective


def _check_cap_order(limits: dict[tuple[CapMeasure, CapScope], int], effective: dict[str, int]) -> None:
    """Ouvertures <= tentatives <= demandes, et ordres de recette <= demandes : sur les plafonds effectifs, puis à
    chaque portée, où des plafonds de campagne inversés ne se cachent pas derrière ceux de la phase."""
    for smaller, larger in _ORDERED_MEASURES:
        if effective[smaller] > effective[larger]:
            raise ValueError(f"plafonds incohérents : {smaller} dépasse {larger}")
        for scope in get_args(CapScope):
            low, high = limits.get((smaller, scope)), limits.get((larger, scope))
            if low is not None and high is not None and low > high:
                raise ValueError(f"plafonds {scope} incohérents : {smaller} dépasse {larger}")


def _check_ranks(plan: RecettePhasePlan) -> None:
    if plan.campaign_loss_budget_usd < plan.phase_loss_budget_usd:
        raise ValueError("le budget de la campagne est inférieur à celui de la phase")
    numbers = [rank.rank for rank in plan.ranks]
    if plan.version == 1 and numbers != list(range(1, len(numbers) + 1)):
        raise ValueError("rangs de la version 1 : numérotés de 1 à n dans l'ordre")
    if numbers != sorted(set(numbers)):
        raise ValueError("numéros de rang strictement croissants")
    for rank in plan.ranks:
        _check_rank(plan, rank)
    for index, first in enumerate(plan.ranks):
        for second in plan.ranks[index + 1 :]:
            overlap = first.window_start <= second.window_end and second.window_start <= first.window_end
            if overlap and (first.symbol, first.side) == (second.symbol, second.side):
                raise ValueError(f"rangs {first.rank} et {second.rank} : même symbole, même sens, fenêtres partagées")


def _check_rank(plan: RecettePhasePlan, rank: RecetteRank) -> None:
    if rank.window_end <= rank.window_start:
        raise ValueError(f"rang {rank.rank} : fenêtre vide ou inversée")
    if rank.window_start < plan.valid_from or rank.window_end > plan.valid_until:
        raise ValueError(f"rang {rank.rank} : fenêtre hors de la validité du plan")
    _check_distances(rank)
    if rank.estimated_stop_risk_usd > plan.phase_loss_budget_usd:
        raise ValueError(f"rang {rank.rank} : risque estimé au stop au-dessus du budget de phase")


def _check_distances(rank: RecetteRank) -> None:
    tolerance = rank.distance_tolerance_points
    target = rank.target_distance_points
    if tolerance >= rank.stop_distance_points or (target is not None and tolerance >= target):
        raise ValueError(f"rang {rank.rank} : la tolérance atteint la distance du stop ou de l'objectif")
    tightened = rank.tightened_stop_distance_points
    if tightened is not None and tightened >= rank.stop_distance_points:
        raise ValueError(f"rang {rank.rank} : le stop resserré n'est pas plus proche que le stop")


def unsupported_exit_refusals(plan: RecettePhasePlan) -> list[str]:
    """Aucune pièce ne ferme après une durée ni ne resserre un stop : un plan qui signe l'une de ces sorties est refusé
    avant la phrase de passe, à l'enregistrement et à l'usage. Chaque refus tombe avec la pièce qui exécute la sortie,
    jamais avant (ADR 0049, amendement 2)."""
    refusals: list[str] = []
    if any(rank.close_after_seconds is not None for rank in plan.ranks):
        refusals.append("sortie prévue non exécutable : fermeture après une durée")
    if any(rank.tightened_stop_distance_points is not None for rank in plan.ranks):
        refusals.append("sortie prévue non exécutable : stop resserré")
    return refusals


def campaign_end(first: RecettePhasePlan) -> datetime:
    """Date de fin d'une campagne, d'après le premier plan de sa première phase (ADR 0049, amendement 1, § 5)."""
    return first.valid_from + timedelta(days=first.max_campaign_calendar_days)


_VERSION_FIELDS: Final = frozenset({"version", "supersedes_version", "issued_at"})


def _caps_by_key(plan: RecettePhasePlan) -> dict[tuple[CapMeasure, CapScope], int]:
    return {(cap.measure, cap.scope): cap.limit for cap in plan.caps}


def _unclassified(previous: RecettePhasePlan, new: RecettePhasePlan, classified: frozenset[str]) -> bool:
    """Un champ que la comparaison ne classe pas vaut « pas un resserrement »."""
    return bool((set(type(previous).model_fields) | set(type(new).model_fields)) - classified)


_SAME_PHASE: Final = (
    "plan_id",
    "campaign_id",
    "phase_id",
    "previous_phase_id",
    "horizon",
    "mandate_id",
    "mode",
    "account_ref",
)
_PHASE_CLASSIFIED: Final = frozenset(
    {
        *_SAME_PHASE,
        *_VERSION_FIELDS,
        "mandate_version",
        "caps",
        "phase_loss_budget_usd",
        "campaign_loss_budget_usd",
        "max_phase_trading_days",
        "max_campaign_calendar_days",
        "max_positions",
        "closing_reserve_requests",
        "valid_from",
        "valid_until",
        "ranks",
    }
)


def phase_plan_change_is_tightening(previous: RecettePhasePlan, new: RecettePhasePlan) -> bool:
    """Vrai si la version ``new`` d'une phase ne fait que resserrer ``previous``."""
    if _unclassified(previous, new, _PHASE_CLASSIFIED):
        return False
    old_caps, new_caps = _caps_by_key(previous), _caps_by_key(new)
    checks = [
        all(getattr(new, name) == getattr(previous, name) for name in _SAME_PHASE),
        new.mandate_version >= previous.mandate_version,
        all(key in new_caps and new_caps[key] <= limit for key, limit in old_caps.items()),
        new.phase_loss_budget_usd <= previous.phase_loss_budget_usd,
        new.campaign_loss_budget_usd <= previous.campaign_loss_budget_usd,
        new.max_phase_trading_days <= previous.max_phase_trading_days,
        new.max_campaign_calendar_days <= previous.max_campaign_calendar_days,
        new.max_positions <= previous.max_positions,
        new.closing_reserve_requests >= previous.closing_reserve_requests,
        new.valid_from >= previous.valid_from and new.valid_until <= previous.valid_until,
        all(rank in previous.ranks for rank in new.ranks),
    ]
    return all(checks)


_SAME_CAMPAIGN: Final = ("campaign_id", "mandate_id", "mode", "account_ref")
_CAMPAIGN_CLASSIFIED: Final = frozenset(
    {
        *_SAME_CAMPAIGN,
        *_VERSION_FIELDS,
        "caps",
        "campaign_loss_budget_usd",
        "max_campaign_calendar_days",
        "closing_reserve_requests",
        # propres à une phase : libres d'une phase à l'autre
        "plan_id",
        "phase_id",
        "previous_phase_id",
        "horizon",
        "mandate_version",
        "valid_from",
        "valid_until",
        "ranks",
        "phase_loss_budget_usd",
        "max_positions",
        "max_phase_trading_days",
    }
)


def campaign_change_is_tightening(earlier: RecettePhasePlan, later: RecettePhasePlan) -> bool:
    """Vrai si le plan ``later`` ne relève rien de ce que ``earlier`` a signé pour la campagne."""
    if _unclassified(earlier, later, _CAMPAIGN_CLASSIFIED):
        return False
    later_caps = _caps_by_key(later)
    checks = [
        all(getattr(later, name) == getattr(earlier, name) for name in _SAME_CAMPAIGN),
        all(
            (measure, scope) in later_caps and later_caps[(measure, scope)] <= limit
            for (measure, scope), limit in _caps_by_key(earlier).items()
            if scope == "CAMPAIGN"
        ),
        later.campaign_loss_budget_usd <= earlier.campaign_loss_budget_usd,
        later.max_campaign_calendar_days <= earlier.max_campaign_calendar_days,
        later.closing_reserve_requests >= earlier.closing_reserve_requests,
    ]
    return all(checks)
