"""Pire prix d'une entrée (ADR 0050, preuve P4) : calcul ``Decimal`` pur, sans horloge, courtier ni réglage caché.

``at_worst_price`` réécrit une demande de dimensionnement comme si l'entrée se faisait au prix le plus défavorable
encore permis : prix vu plus une tolérance, valeur du pas augmentée d'une réserve, marge augmentée avec le prix. Le
dimensionnement existant (``size_entry``, ``size_acceptance``) s'applique ensuite tel quel. La demande rendue n'est
jamais plus permissive que celle reçue ; un cas incalculable est un refus.

Le stop se juge au prix **vu** : au pire prix seul, un achat dont le stop est au-dessus du marché, mais sous le pire
prix, passerait pour protégé.

Les deux seuils sont PROVISOIRES et n'ont aucune valeur par défaut ici : ils viennent de la configuration ou du mandat
signé (ADR 0050, point 10). Le pire prix protège par rapport au prix lu avant l'envoi. Il ne dit rien du prix que le
courtier donnera, et le stop peut être exécuté plus loin que son prix.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal
from typing import Final

from traderia.control.risk.sizing import RULE_STOP_SIDE, SizingRefusal, SizingRequest, stop_distance
from traderia.core.contracts import CheckResult, OrderType, Side
from traderia.core.contracts.enums import ExecutionMode

ONE: Final = Decimal("1")

RULE_ORDER_TYPE: Final = "risk.order_type.unbounded_entry"
RULE_WORST_PRICE: Final = "risk.sizing.worst_price"

# Hypothèse nommée : un ordre limite n'est jamais exécuté plus mal que son prix. Non démontrée chez XM ; tant qu'elle ne
# l'est pas, toute entrée limite est refusée (complément 1-a), sans exception codée.
LIMIT_FILL_HYPOTHESIS: Final = "H-XM-LIMIT-FILL"
# Modes où le courtier refuse au-delà de l'écart demandé. En ``MARKET`` et ``EXCHANGE``, il ignore cet écart.
BOUNDED_MODES: Final = frozenset({ExecutionMode.INSTANT, ExecutionMode.REQUEST})


@dataclass(frozen=True, slots=True, kw_only=True)
class WorstPriceThresholds:
    """Seuils provisoires, toujours fournis par l'appelant. Les bornes refusent une valeur aberrante ; une réserve
    négative ou une tolérance nulle rendrait le calcul plus permissif, elle est refusée aussi."""

    tolerance_points: int
    tick_value_reserve: Decimal

    def __post_init__(self) -> None:
        if not 1 <= self.tolerance_points <= 100:
            raise ValueError(f"tolerance_points={self.tolerance_points} hors bornes [1, 100]")
        if not Decimal("0") <= self.tick_value_reserve <= Decimal("0.01"):
            raise ValueError(f"tick_value_reserve={self.tick_value_reserve} hors bornes [0, 0.01]")


def check_entry_order_type(*, order_type: OrderType, execution_mode: ExecutionMode) -> CheckResult:
    """Une entrée n'est permise que si son prix peut être borné. Rien ici ne convertit un type d'ordre en un autre."""
    if order_type is OrderType.LIMIT:
        detail = f"entrée limite refusée tant que {LIMIT_FILL_HYPOTHESIS} n'est pas démontrée"
    elif order_type is not OrderType.MARKET:
        detail = f"entrée {order_type.value} refusée : elle se déclenche au marché, sans prix borné"
    elif execution_mode not in BOUNDED_MODES:
        detail = f"entrée au marché refusée : le mode {execution_mode.value} ne borne pas le prix"
    else:
        return CheckResult(rule_id=RULE_ORDER_TYPE, passed=True)
    return CheckResult(rule_id=RULE_ORDER_TYPE, passed=False, detail=detail)


def worst_entry_price(
    *, side: Side, seen: Decimal, tolerance_points: int, point: Decimal, tick_size: Decimal
) -> Decimal | None:
    """Prix vu, plus la tolérance dans le sens défavorable, arrondi au pas **vers le prix vu**. ``None`` si aucun prix
    du pas n'existe entre les deux (pas plus grand que la tolérance), ou si le résultat n'est pas positif."""
    reach = Decimal(tolerance_points) * point
    if side is Side.BUY:
        worst = ((seen + reach) / tick_size).to_integral_value(rounding=ROUND_FLOOR) * tick_size
        return worst if worst >= seen else None
    worst = ((seen - reach) / tick_size).to_integral_value(rounding=ROUND_CEILING) * tick_size
    return worst if Decimal("0") < worst <= seen else None


def at_worst_price(request: SizingRequest, *, thresholds: WorstPriceThresholds) -> SizingRequest | SizingRefusal:
    """``request.entry`` est le prix vu : ``ask`` pour un achat, ``bid`` pour une vente. La demande rendue porte le pire
    prix dans ``entry`` ; elle se passe telle quelle au dimensionnement."""
    seen, spec = request.entry, request.spec
    if stop_distance(side=request.side, entry=seen, stop=request.stop) is None:
        return SizingRefusal(RULE_STOP_SIDE, "stop absent du côté protecteur du prix vu")
    worst = worst_entry_price(
        side=request.side,
        seen=seen,
        tolerance_points=thresholds.tolerance_points,
        point=spec.point,
        tick_size=spec.tick_size,
    )
    if worst is None:
        return SizingRefusal(RULE_WORST_PRICE, "aucun pire prix calculable au pas du symbole")
    # La marge suit le prix quand il monte ; elle ne baisse jamais, même pour une vente au pire prix plus bas.
    margin = request.margin_per_lot * max(worst / seen, ONE)
    prudent_spec = spec.model_copy(update={"tick_value": spec.tick_value * (ONE + thresholds.tick_value_reserve)})
    return replace(request, spec=prudent_spec, entry=worst, margin_per_lot=margin)
