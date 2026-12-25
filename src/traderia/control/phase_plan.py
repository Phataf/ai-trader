"""Règles pures du plan de phase de recette (ADR 0049 et ses amendements 1 et 2) : enregistrement et usage.

Ni base, ni horloge, ni ordre : l'appelant (registre des documents, passerelle) lit le journal et le mandat sous le
verrou du compte, puis passe les faits en paramètres. Les sorties ne sont jamais jugées ici : un plafond atteint ne
bloque que les entrées et les changements qui ne réduisent pas l'exposition.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from traderia.core.contracts import (
    CapScope,
    Mandate,
    OrderType,
    RecettePhasePlan,
    RecetteRank,
    Side,
    campaign_change_is_tightening,
    campaign_end,
    phase_plan_change_is_tightening,
    unsupported_exit_refusals,
)


@dataclass(frozen=True, slots=True)
class CampaignReading:
    """Lecture complète du journal des commandes d'une campagne, faite sous le verrou du compte. ``requests`` compte
    toute commande signée, en cours d'envoi, d'issue inconnue ou envoyée. Une lecture manquante ou en échec ne se
    représente pas : l'appelant passe ``None``."""

    campaign_id: str
    requests: int


@dataclass(frozen=True, slots=True)
class PhaseCounts:
    """Faits lus au journal, par étiquette : une phase, ou la campagne entière."""

    requests: int = 0
    open_attempts: int = 0
    opens: int = 0  # exécutions constatées
    unknown_opens: int = 0  # ouvertures envoyées sans issue constatée, en cours comprises
    acceptance_orders: int = 0  # constatés et rapprochés
    unknown_acceptance_orders: int = 0  # envoyés et non rapprochés, en cours compris


@dataclass(frozen=True, slots=True)
class PhaseJournal:
    """Faits d'une phase, de sa campagne et du compte, lus sous le verrou du compte.

    ``ceilings_posted`` : portées des arrêts ``PHASE_CEILING`` enregistrés qui valent pour cette phase, c'est-à-dire le
    sien et tout arrêt de portée ``CAMPAIGN`` de la campagne. L'appelant les enregistre durablement avec le refus et les
    relit après un redémarrage ; il ne les recalcule jamais depuis les pertes ou les compteurs du moment : un arrêt de
    campagne ne se relève ni par un gain, ni par une issue inconnue réconciliée ensuite."""

    phase: PhaseCounts
    campaign: PhaseCounts
    consumed_ranks: frozenset[int]  # rangs de cette phase, jamais libérés
    # pertes : réalisé plus perte au stop de la position ouverte, coûts compris ; jamais négatives, et un gain latent ne
    # compense rien (règle de ``loss_budget_consumed``)
    phase_loss_usd: Decimal
    campaign_loss_usd: Decimal
    open_positions: int  # du compte, toutes phases confondues : ouvertes ou d'issue inconnue
    phase_trading_days: int  # jours de trading de la phase, aujourd'hui compris
    ceilings_posted: frozenset[CapScope]


@dataclass(frozen=True, slots=True)
class EntryRequest:
    """Ouverture à juger : l'ordre tel qu'il partirait. Le prix de référence (``ask`` à l'achat, ``bid`` à la vente) et
    le ``point`` du symbole sont lus par le contrôle au moment de juger, jamais fournis par l'intention.
    ``stop_loss_usd`` est la perte au stop calculée par le contrôle au pire prix permis, coûts compris."""

    account_ref: str
    symbol: str
    side: Side
    order_type: OrderType
    reference_price: Decimal
    point: Decimal
    stop_loss: Decimal
    take_profit: Decimal | None
    volume_lots: Decimal
    symbol_min_lots: Decimal
    stop_loss_usd: Decimal


@dataclass(frozen=True, slots=True)
class CapFindings:
    """Refus d'un plafond ou d'un budget, et portées à arrêter. ``ceilings`` vide : aucun arrêt à enregistrer."""

    refusals: tuple[str, ...]
    ceilings: frozenset[CapScope]


@dataclass(frozen=True, slots=True)
class EntryVerdict:
    rank: int | None  # rang à consommer si l'entrée est admise
    refusals: tuple[str, ...]
    ceilings: frozenset[CapScope]  # PHASE_CEILING à enregistrer avec le refus, par portée

    @property
    def admitted(self) -> bool:
        return not self.refusals


def _latest_campaign(registered: Sequence[RecettePhasePlan], account_ref: str) -> str | None:
    return next((p.campaign_id for p in reversed(registered) if p.account_ref == account_ref), None)


def _budget_refusals(plan: RecettePhasePlan, mandate: Mandate) -> list[str]:
    total = mandate.loss_budget.total_usd
    if total is None:
        return ["mandat sans budget total de perte : plan refusé"]
    if max(plan.phase_loss_budget_usd, plan.campaign_loss_budget_usd) > total:
        return ["budget du plan au-dessus du budget total de perte du mandat"]
    return []


def _mandate_refusals(plan: RecettePhasePlan, mandate: Mandate) -> list[str]:
    refusals: list[str] = []
    if (plan.mandate_id, plan.mandate_version) != (mandate.mandate_id, mandate.version):
        refusals.append("le plan ne nomme pas la version du mandat en vigueur")
    if mandate.mode is not plan.mode:
        refusals.append("le mandat cité n'est pas un mandat de démo")
    if plan.account_ref not in mandate.account_refs:
        refusals.append("le compte du plan n'est pas un compte du mandat")
    allowed = mandate.allowed_symbols
    if allowed is not None and any(rank.symbol not in allowed for rank in plan.ranks):
        refusals.append("un symbole d'un rang n'est pas permis par le mandat")
    return refusals + _budget_refusals(plan, mandate)


def plan_registration_refusals(
    plan: RecettePhasePlan,
    registered: Sequence[RecettePhasePlan],
    *,
    mandate: Mandate,
    now: datetime,
    open_campaign: CampaignReading | None,
) -> tuple[str, ...]:
    """Raisons de refuser l'enregistrement de ``plan`` (vide : accepté). ``registered`` : tous les plans déjà
    enregistrés, expirés compris, dans l'ordre d'enregistrement. ``mandate`` : la version en vigueur. Un plan qui ne
    resserre pas est refusé, jamais différé : contrairement au mandat, aucune hausse n'est admise après un délai.

    Limite : un mandat qui ne liste aucun symbole ne restreint ici aucun rang ; la classe d'actif relève du Risk
    Engine, qui juge chaque ordre."""
    refusals = unsupported_exit_refusals(plan) + _mandate_refusals(plan, mandate)
    phase = (plan.campaign_id, plan.phase_id)
    if any(p.plan_id == plan.plan_id and (p.campaign_id, p.phase_id) != phase for p in registered):
        refusals.append("plan_id déjà pris par une autre phase")
    campaign = [p for p in registered if p.campaign_id == plan.campaign_id]
    if campaign:
        refusals += _continuation_refusals(plan, campaign, registered, now)
    else:
        refusals += _new_campaign_refusals(plan, registered, now, open_campaign)
    return tuple(refusals)


def _new_campaign_refusals(
    plan: RecettePhasePlan,
    registered: Sequence[RecettePhasePlan],
    now: datetime,
    open_campaign: CampaignReading | None,
) -> list[str]:
    refusals: list[str] = []
    if plan.version != 1 or plan.previous_phase_id is not None:
        refusals.append("la première phase d'une campagne est une version 1 sans phase précédente")
    latest = _latest_campaign(registered, plan.account_ref)
    if latest is None:
        return refusals
    first = next(p for p in registered if p.campaign_id == latest)
    if now >= campaign_end(first):
        return refusals
    proven_empty = open_campaign is not None and open_campaign.campaign_id == latest and open_campaign.requests == 0
    if not proven_empty:
        refusals.append(f"la campagne {latest} n'est pas close sur ce compte")
    return refusals


def _continuation_refusals(
    plan: RecettePhasePlan,
    campaign: Sequence[RecettePhasePlan],
    registered: Sequence[RecettePhasePlan],
    now: datetime,
) -> list[str]:
    first, last = campaign[0], campaign[-1]  # une phase suivie ne reçoit plus de version : last est la dernière phase
    refusals: list[str] = []
    if _latest_campaign(registered, first.account_ref) != plan.campaign_id:
        refusals.append("campagne remplacée : elle ne reçoit plus aucun plan")
    if now >= campaign_end(first):
        refusals.append("campagne close")
    if plan.valid_until > first.valid_from + timedelta(days=plan.max_campaign_calendar_days):
        refusals.append("le plan finit après la durée de la campagne")
    versions = [p for p in campaign if p.phase_id == plan.phase_id]
    if versions:
        refusals += _version_refusals(plan, versions[-1], last)
    else:
        refusals += _next_phase_refusals(plan, last)
    return refusals


def _version_refusals(plan: RecettePhasePlan, current: RecettePhasePlan, last: RecettePhasePlan) -> list[str]:
    refusals: list[str] = []
    if plan.phase_id != last.phase_id:
        refusals.append("une phase déjà suivie ne reçoit plus de version")
    if plan.version != current.version + 1:
        refusals.append(f"version attendue : {current.version + 1}")
    if not phase_plan_change_is_tightening(current, plan):
        refusals.append("une nouvelle version ne peut que resserrer")
    return refusals


def _next_phase_refusals(plan: RecettePhasePlan, previous: RecettePhasePlan) -> list[str]:
    refusals: list[str] = []
    if plan.version != 1:
        refusals.append("une phase neuve commence à la version 1")
    if plan.previous_phase_id != previous.phase_id:
        refusals.append(f"la phase précédente est {previous.phase_id}")
    if not campaign_change_is_tightening(previous, plan):
        refusals.append("la phase relève un plafond, un budget ou une durée de la campagne")
    if plan.valid_from < previous.valid_until:
        refusals.append("les phases ne se chevauchent pas")
    return refusals


def request_cap_refusals(plan: RecettePhasePlan, journal: PhaseJournal) -> CapFindings:
    """Plafonds de demandes pour une demande de plus, réserve de fermeture comprise : ouverture ou changement qui ne
    réduit pas l'exposition. Tout refus d'ici arrête la portée du plafond atteint."""
    refusals: list[str] = []
    ceilings: set[CapScope] = set()
    for cap in plan.caps:
        counts = journal.phase if cap.scope == "PHASE" else journal.campaign
        if cap.measure == "TRADE_REQUESTS" and counts.requests + 1 + plan.closing_reserve_requests > cap.limit:
            refusals.append(f"plafond des demandes atteint ({cap.scope}), réserve de fermeture comprise")
            ceilings.add(cap.scope)
    return CapFindings(tuple(refusals), frozenset(ceilings))


def _open_cap_refusals(plan: RecettePhasePlan, journal: PhaseJournal) -> CapFindings:
    refusals: list[str] = []
    ceilings: set[CapScope] = set()
    for cap in plan.caps:
        counts = journal.phase if cap.scope == "PHASE" else journal.campaign
        used = {
            "OPEN_ATTEMPTS": counts.open_attempts,
            "OPENS": counts.opens + counts.unknown_opens,  # les issues inconnues comptent au pire
            "ACCEPTANCE_ORDERS": counts.acceptance_orders + counts.unknown_acceptance_orders,
        }.get(cap.measure)
        if used is not None and used + 1 > cap.limit:
            refusals.append(f"plafond {cap.measure} atteint ({cap.scope})")
            ceilings.add(cap.scope)
    return CapFindings(tuple(refusals), frozenset(ceilings))


def _plan_in_force_refusals(
    plan: RecettePhasePlan,
    registered: Sequence[RecettePhasePlan],
    mandate: Mandate,
    now: datetime,
) -> list[str]:
    refusals = unsupported_exit_refusals(plan)
    versions = [p for p in registered if (p.campaign_id, p.phase_id) == (plan.campaign_id, plan.phase_id)]
    if not versions or versions[-1] != plan:
        refusals.append("ce plan n'est pas la version en vigueur de sa phase")
    if _latest_campaign(registered, plan.account_ref) != plan.campaign_id:
        refusals.append("campagne remplacée")
    if not plan.valid_from <= now < plan.valid_until:
        refusals.append("plan hors de sa validité")
    same = mandate.mandate_id == plan.mandate_id and mandate.mode is plan.mode
    if not same or mandate.version < plan.mandate_version:
        refusals.append("plan rattaché à un autre mandat")
        return refusals
    if plan.account_ref not in mandate.account_refs:
        refusals.append("le compte du plan n'est plus un compte du mandat")
    return refusals + _budget_refusals(plan, mandate)


def _within(gap: Decimal, signed_points: int, tolerance_points: int, point: Decimal) -> bool:
    """Écart de prix admis : jamais au-delà de la distance signée, plus court de la tolérance au plus."""
    return (signed_points - tolerance_points) * point <= gap <= signed_points * point


def _matches(rank: RecetteRank, request: EntryRequest) -> bool:
    """L'ordre correspond au rang par le type, la taille et ses distances au prix de référence, sans arrondi."""
    if (rank.order_type, rank.volume_lots) != (request.order_type, request.volume_lots):
        return False
    tolerance, point = rank.distance_tolerance_points, request.point
    away = 1 if request.side is Side.BUY else -1  # sens de l'objectif vu du prix de référence
    stop_gap = away * (request.reference_price - request.stop_loss)
    if not _within(stop_gap, rank.stop_distance_points, tolerance, point):
        return False
    if rank.target_distance_points is None or request.take_profit is None:
        return rank.target_distance_points is None and request.take_profit is None
    target_gap = away * (request.take_profit - request.reference_price)
    return _within(target_gap, rank.target_distance_points, tolerance, point)


def _rank_refusals(
    plan: RecettePhasePlan, request: EntryRequest, journal: PhaseJournal, now: datetime
) -> tuple[RecetteRank | None, list[str]]:
    # le contrat interdit deux rangs de même symbole et de même sens à un même instant : un seul au plus
    match = next(
        (
            r
            for r in plan.ranks
            if (r.symbol, r.side) == (request.symbol, request.side) and r.window_start <= now <= r.window_end
        ),
        None,
    )
    refusals: list[str] = []
    if request.volume_lots != request.symbol_min_lots:
        refusals.append("taille différente du volume minimal du symbole")
    if request.stop_loss_usd <= 0:
        refusals.append("perte au stop non calculée")
    if request.reference_price <= 0 or request.point <= 0:
        refusals.append("prix de référence ou point du symbole absent")
        match = None
    if match is None or not _matches(match, request):
        refusals.append("aucun rang du plan ne correspond à cette intention")
        return None, refusals
    if match.rank in journal.consumed_ranks:
        refusals.append(f"rang {match.rank} déjà consommé")
    if request.stop_loss_usd > match.estimated_stop_risk_usd:
        refusals.append(f"perte au stop au-dessus du risque estimé signé au rang {match.rank}")
    return match, refusals


def _budget_use(plan: RecettePhasePlan, journal: PhaseJournal, new_loss: Decimal) -> CapFindings:
    """Budget atteint : refus et arrêt de sa portée. Budget que l'entrée dépasserait : refus seul."""
    refusals: list[str] = []
    ceilings: set[CapScope] = set()
    budgets: tuple[tuple[CapScope, str, Decimal, Decimal], ...] = (
        ("PHASE", "de la phase", journal.phase_loss_usd, plan.phase_loss_budget_usd),
        ("CAMPAIGN", "de la campagne", journal.campaign_loss_usd, plan.campaign_loss_budget_usd),
    )
    for scope, name, spent, budget in budgets:
        if spent >= budget:
            refusals.append(f"budget de perte {name} atteint")
            ceilings.add(scope)
        elif spent + new_loss > budget:
            refusals.append(f"l'entrée ferait dépasser le budget de perte {name}")
    return CapFindings(tuple(refusals), frozenset(ceilings))


def entry_verdict(
    plan: RecettePhasePlan,
    request: EntryRequest,
    journal: PhaseJournal,
    *,
    mandate: Mandate,
    registered: Sequence[RecettePhasePlan],
    now: datetime,
) -> EntryVerdict:
    """Juge une ouverture de recette. ``mandate`` : version en vigueur. ``registered`` : tous les plans enregistrés,
    dans l'ordre. Le refus qui fait foi se fait au point d'envoi, avec l'inscription « envoyée »."""
    refusals = _plan_in_force_refusals(plan, registered, mandate, now)
    if request.account_ref != plan.account_ref:
        refusals.append("le compte de l'ordre n'est pas celui du plan")
    if journal.phase_trading_days > plan.max_phase_trading_days:
        refusals.append("durée de la phase dépassée, en jours de trading")
    if journal.open_positions >= plan.max_positions:
        refusals.append("une position est déjà ouverte")
    refusals += [f"arrêt enregistré (PHASE_CEILING, {scope})" for scope in sorted(journal.ceilings_posted)]
    match, rank_refusals = _rank_refusals(plan, request, journal, now)
    findings = (
        request_cap_refusals(plan, journal),
        _open_cap_refusals(plan, journal),
        _budget_use(plan, journal, request.stop_loss_usd),
    )
    refusals += rank_refusals
    refusals += [refusal for found in findings for refusal in found.refusals]
    ceilings = frozenset(scope for found in findings for scope in found.ceilings)
    admitted_rank = match.rank if match is not None and not refusals else None
    return EntryVerdict(rank=admitted_rank, refusals=tuple(refusals), ceilings=ceilings)
