"""Dimensionnement d'une entrée (AC1-16, AC1-33, ADR 0021) : arithmétique ``Decimal`` pure, sans horloge ni courtier.

Le risque s'applique au capital de dimensionnement, jamais au-delà du capital de trading ; la taille est arrondie vers
le bas au pas du symbole, plafonnée au maximum, puis réduite jusqu'à tenir dans la marge permise. Sous le volume
minimal, l'entrée est refusée : on ne relève jamais ni le risque ni le levier pour atteindre le minimum.

Aucune entrée ne dépend d'un objectif, d'une échéance de cycle ou d'un historique de pertes : ces notions n'existent
pas ici (règle absolue 12).
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_FLOOR, Decimal
from typing import Final

from traderia.core.contracts import Side, SizingBase, SizingRules, SymbolSpec

ZERO: Final = Decimal("0")

RULE_STOP_SIDE: Final = "risk.sizing.stop_side"
RULE_NO_CAPITAL: Final = "risk.sizing.no_capital"
RULE_TICK_VALUE: Final = "risk.sizing.tick_value_unknown"
RULE_MARGIN_UNKNOWN: Final = "risk.sizing.margin_unknown"
RULE_NO_RISK_ROOM: Final = "risk.sizing.no_risk_room"
RULE_NO_MARGIN_ROOM: Final = "risk.sizing.no_margin_room"
RULE_BELOW_MIN_VOLUME: Final = "risk.sizing.below_min_volume"
RULE_ACCEPTANCE_SCOPE: Final = "risk.sizing.acceptance_scope"
RULE_ACCEPTANCE_MIN_UNKNOWN: Final = "risk.sizing.acceptance_min_unknown"
RULE_ACCEPTANCE_OVER_RISK: Final = "risk.sizing.acceptance_over_risk"
RULE_ACCEPTANCE_OVER_MARGIN: Final = "risk.sizing.acceptance_over_margin"

# Règle T1 (V25) : les ordres de recette ne partent que du terminal R, en démo. Référence logique du compte de R :
# hypothèse H-ACCOUNT-R-REF (docs/runbook/xm-facts.md) ; A observe et ne trade jamais.
ACCEPTANCE_ACCOUNT: Final = "xm-demo-r"


def sizing_capital(*, trading_capital: Decimal, capital_reference: Decimal, rules: SizingRules) -> Decimal:
    """Capital servant au dimensionnement : jamais négatif, jamais au-delà du capital de trading (réserve exclue)."""
    available = max(trading_capital, ZERO)
    if rules.base is SizingBase.CURRENT_CAPITAL:
        return available
    if rules.base is SizingBase.REFERENCE_CAPITAL:
        return min(available, capital_reference)
    return min(available, capital_reference * rules.cap_multiple)


def floor_to_step(volume: Decimal, step: Decimal) -> Decimal:
    """Plus grand multiple du pas inférieur ou égal au volume (zéro pour un volume négatif)."""
    if volume <= ZERO:
        return ZERO
    return (volume / step).to_integral_value(rounding=ROUND_FLOOR) * step


def stop_distance(*, side: Side, entry: Decimal, stop: Decimal) -> Decimal | None:
    """Distance au stop du côté protecteur, ou ``None`` si le stop est du mauvais côté ou confondu avec l'entrée."""
    distance = entry - stop if side is Side.BUY else stop - entry
    return distance if distance > ZERO else None


@dataclass(frozen=True, slots=True)
class SizingRequest:
    """Entrées du dimensionnement, toutes déjà vérifiées par l'appelant (fraîcheur, provenance, mandat)."""

    spec: SymbolSpec
    side: Side
    entry: Decimal
    stop: Decimal
    sizing_capital: Decimal
    trading_capital: Decimal
    risk_fraction: Decimal  # déjà bornée par le mandat : min(souhait, risk_per_trade)
    max_margin_fraction: Decimal
    margin_used: Decimal
    margin_per_lot: Decimal  # mesurée (order_calc_margin) ou calculée ; zéro ou moins : inconnue, donc refus
    cost_per_lot: Decimal = ZERO  # coûts estimés à la clôture (commission, écart) ajoutés à la perte au stop
    risk_cap: Decimal | None = None  # plafond absolu supplémentaire : risque ouvert, budget de perte restant


@dataclass(frozen=True, slots=True)
class SizedEntry:
    volume_lots: Decimal
    risk_amount: Decimal
    margin_required: Decimal
    loss_per_lot: Decimal


@dataclass(frozen=True, slots=True)
class SizingRefusal:
    rule_id: str
    detail: str


def _input_refusal(request: SizingRequest) -> SizingRefusal | None:
    if stop_distance(side=request.side, entry=request.entry, stop=request.stop) is None:
        return SizingRefusal(RULE_STOP_SIDE, "stop absent du côté protecteur")
    if request.spec.tick_value <= ZERO:
        return SizingRefusal(RULE_TICK_VALUE, "valeur du tick nulle : perte au stop incalculable")
    if request.margin_per_lot <= ZERO:
        return SizingRefusal(RULE_MARGIN_UNKNOWN, "marge par lot inconnue")
    if request.sizing_capital <= ZERO or request.trading_capital <= ZERO:
        return SizingRefusal(RULE_NO_CAPITAL, "capital de dimensionnement nul")
    return None


def size_entry(request: SizingRequest) -> SizedEntry | SizingRefusal:
    """Volume d'une entrée, ou refus motivé. Aucune branche ne relève le volume au minimum."""
    refusal = _input_refusal(request)
    if refusal is not None:
        return refusal
    spec = request.spec
    distance = request.entry - request.stop if request.side is Side.BUY else request.stop - request.entry
    loss_per_lot = distance / spec.tick_size * spec.tick_value + max(request.cost_per_lot, ZERO)
    risk_budget = request.sizing_capital * request.risk_fraction
    if request.risk_cap is not None:
        risk_budget = min(risk_budget, request.risk_cap)
    if risk_budget <= ZERO:
        return SizingRefusal(RULE_NO_RISK_ROOM, "aucun risque disponible")

    margin_room = request.trading_capital * request.max_margin_fraction - request.margin_used
    if margin_room <= ZERO:
        return SizingRefusal(RULE_NO_MARGIN_ROOM, "marge permise déjà consommée")

    by_risk = risk_budget / loss_per_lot
    by_margin = margin_room / request.margin_per_lot
    volume = floor_to_step(min(by_risk, by_margin, spec.volume_max), spec.volume_step)
    if volume < spec.volume_min or volume <= ZERO:
        return SizingRefusal(
            RULE_BELOW_MIN_VOLUME,
            f"volume permis {volume} sous le minimum {spec.volume_min} : abstention",
        )
    return SizedEntry(
        volume_lots=volume,
        risk_amount=volume * loss_per_lot,
        margin_required=volume * request.margin_per_lot,
        loss_per_lot=loss_per_lot,
    )


def size_acceptance(request: SizingRequest) -> SizedEntry | SizingRefusal:
    """Règle T1 : un ordre de recette a pour taille le volume minimal du symbole, tel quel (jamais au-dessus, jamais
    arrondi). Il n'est admis que si ce minimum tient dans le risque et la marge permis ; sinon, refus. Un minimum
    inconnu (nul, ou au-delà du maximum) est un refus."""
    refusal = _input_refusal(request)
    if refusal is not None:
        return refusal
    spec = request.spec
    volume = spec.volume_min
    if volume <= ZERO or volume > spec.volume_max:
        return SizingRefusal(RULE_ACCEPTANCE_MIN_UNKNOWN, "volume minimal du symbole inconnu : refus")
    distance = request.entry - request.stop if request.side is Side.BUY else request.stop - request.entry
    loss_per_lot = distance / spec.tick_size * spec.tick_value + max(request.cost_per_lot, ZERO)
    risk_budget = request.sizing_capital * request.risk_fraction
    if request.risk_cap is not None:
        risk_budget = min(risk_budget, request.risk_cap)
    if risk_budget <= ZERO:
        return SizingRefusal(RULE_NO_RISK_ROOM, "aucun risque disponible")
    risk_amount = volume * loss_per_lot
    if risk_amount > risk_budget:
        return SizingRefusal(RULE_ACCEPTANCE_OVER_RISK, f"risque au minimum {risk_amount} au-delà de {risk_budget}")
    margin_room = request.trading_capital * request.max_margin_fraction - request.margin_used
    margin_required = volume * request.margin_per_lot
    if margin_required > margin_room:
        return SizingRefusal(
            RULE_ACCEPTANCE_OVER_MARGIN, f"marge au minimum {margin_required} au-delà de {max(margin_room, ZERO)}"
        )
    return SizedEntry(
        volume_lots=volume, risk_amount=risk_amount, margin_required=margin_required, loss_per_lot=loss_per_lot
    )
