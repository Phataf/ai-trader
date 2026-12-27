"""Pire prix d'une entrée (ADR 0050, preuve P4) : bornes, arrondi, taille prudente, type d'ordre. Rien n'est envoyé.

La propriété principale : pour tout prix d'entrée permis, du prix vu au pire prix, la perte au stop ne dépasse jamais
le risque approuvé. Les seuils viennent toujours de l'appelant ; ceux d'ici sont des valeurs d'essai.
"""

from __future__ import annotations

import dataclasses
import inspect
from decimal import Decimal
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.factories import symbol_spec
from traderia.control.risk import worst_price
from traderia.control.risk.sizing import (
    RULE_ACCEPTANCE_OVER_RISK,
    RULE_BELOW_MIN_VOLUME,
    RULE_STOP_SIDE,
    RULE_TICK_VALUE,
    SizedEntry,
    SizingRefusal,
    SizingRequest,
    size_acceptance,
    size_entry,
)
from traderia.control.risk.worst_price import (
    LIMIT_FILL_HYPOTHESIS,
    RULE_ORDER_TYPE,
    RULE_WORST_PRICE,
    WorstPriceThresholds,
    at_worst_price,
    check_entry_order_type,
    worst_entry_price,
)
from traderia.core.contracts import OrderType, Side
from traderia.core.contracts.enums import ExecutionMode

pytestmark = pytest.mark.unit

THRESHOLDS = WorstPriceThresholds(tolerance_points=20, tick_value_reserve=Decimal("0.001"))
NO_RESERVE = WorstPriceThresholds(tolerance_points=20, tick_value_reserve=Decimal("0"))
SPEC = symbol_spec()  # XAUUSD fictif : point et pas 0,01, valeur du pas 1
SEEN = Decimal("2000.20")


def request(**over: Any) -> SizingRequest:
    base: dict[str, Any] = dict(
        spec=SPEC,
        side=Side.BUY,
        entry=SEEN,
        stop=Decimal("1998.40"),
        sizing_capital=Decimal("100"),
        trading_capital=Decimal("100"),
        risk_fraction=Decimal("0.02"),
        max_margin_fraction=Decimal("0.5"),
        margin_used=Decimal("0"),
        margin_per_lot=Decimal("1000"),
    )
    return SizingRequest(**{**base, **over})


def prudent(source: SizingRequest, thresholds: WorstPriceThresholds = THRESHOLDS) -> SizingRequest:
    result = at_worst_price(source, thresholds=thresholds)
    assert isinstance(result, SizingRequest)
    return result


# --- pire prix et arrondi ------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("side", "expected"), [(Side.BUY, Decimal("2000.40")), (Side.SELL, Decimal("2000.00"))], ids=["buy", "sell"]
)
def test_the_worst_price_is_the_seen_price_plus_the_tolerance_against_us(side: Side, expected: Decimal) -> None:
    worst = worst_entry_price(
        side=side, seen=SEEN, tolerance_points=20, point=Decimal("0.01"), tick_size=Decimal("0.01")
    )
    assert worst == expected


@pytest.mark.parametrize(
    ("side", "expected"), [(Side.BUY, Decimal("2000.25")), (Side.SELL, Decimal("2000.00"))], ids=["buy", "sell"]
)
def test_the_worst_price_is_rounded_towards_the_seen_price(side: Side, expected: Decimal) -> None:
    # Pas de 0,25 et tolérance de 0,20 : l'arrondi reste dans la tolérance, jamais au-delà.
    seen = Decimal("2000.10") if side is Side.BUY else Decimal("2000.15")
    worst = worst_entry_price(
        side=side, seen=seen, tolerance_points=20, point=Decimal("0.01"), tick_size=Decimal("0.25")
    )
    assert worst == expected


@pytest.mark.parametrize("side", list(Side))
def test_no_grid_price_within_the_tolerance_is_a_refusal(side: Side) -> None:
    # Pas de 1 : aucun multiple entre 2000,40 et 2000,60, dans un sens comme dans l'autre.
    source = request(
        spec=symbol_spec(tick_size=Decimal("1")),
        side=side,
        entry=Decimal("2000.40") if side is Side.BUY else Decimal("2000.60"),
        stop=Decimal("1990") if side is Side.BUY else Decimal("2010"),
    )
    refusal = at_worst_price(source, thresholds=THRESHOLDS)
    assert isinstance(refusal, SizingRefusal)
    assert refusal.rule_id == RULE_WORST_PRICE


def test_a_sell_whose_worst_price_is_not_positive_is_a_refusal() -> None:
    source = request(side=Side.SELL, entry=Decimal("0.10"), stop=Decimal("0.50"))
    refusal = at_worst_price(source, thresholds=THRESHOLDS)
    assert isinstance(refusal, SizingRefusal)
    assert refusal.rule_id == RULE_WORST_PRICE


# --- demande prudente ----------------------------------------------------------------------------------------------


def test_the_measured_case_is_sized_at_the_worst_price() -> None:
    # Texte n° 1, § 4 : 1,80 USD au prix vu deviennent 2,00 USD au pire prix, pour 0,01 lot, réserve à part.
    seen = size_entry(request())
    worst = size_entry(prudent(request(), NO_RESERVE))
    assert isinstance(seen, SizedEntry)
    assert isinstance(worst, SizedEntry)
    assert (seen.volume_lots, seen.risk_amount) == (Decimal("0.01"), Decimal("1.80"))
    assert (worst.volume_lots, worst.risk_amount) == (Decimal("0.01"), Decimal("2.00"))


def test_the_tick_value_reserve_can_refuse_the_minimum_volume() -> None:
    # Même cas, avec 0,1 % de réserve : 2,002 USD au minimum pour 2,00 USD permis.
    refusal = size_entry(prudent(request()))
    assert isinstance(refusal, SizingRefusal)
    assert refusal.rule_id == RULE_BELOW_MIN_VOLUME


@pytest.mark.parametrize(
    ("side", "stop"), [(Side.BUY, Decimal("2000.30")), (Side.SELL, Decimal("2000.10"))], ids=["buy", "sell"]
)
def test_a_stop_between_the_seen_and_the_worst_price_is_on_the_wrong_side(side: Side, stop: Decimal) -> None:
    # Au pire prix seul, ce stop paraîtrait protecteur ; au prix vu, il est déjà franchi.
    refusal = at_worst_price(request(side=side, stop=stop), thresholds=THRESHOLDS)
    assert isinstance(refusal, SizingRefusal)
    assert refusal.rule_id == RULE_STOP_SIDE


def test_the_margin_rises_with_the_price_and_never_falls() -> None:
    buy = prudent(request())
    sell = prudent(request(side=Side.SELL, stop=Decimal("2002")))
    assert buy.margin_per_lot == Decimal("1000") * (Decimal("2000.40") / SEEN)
    assert sell.margin_per_lot == Decimal("1000")


def test_an_unknown_tick_value_stays_a_refusal() -> None:
    source = request(spec=symbol_spec(tick_value=Decimal("0")))
    refusal = size_entry(prudent(source))
    assert isinstance(refusal, SizingRefusal)
    assert refusal.rule_id == RULE_TICK_VALUE


def test_nothing_else_of_the_request_changes() -> None:
    source = request(cost_per_lot=Decimal("7"), risk_cap=Decimal("1.5"))
    result = prudent(source)
    assert dataclasses.replace(result, spec=source.spec, entry=source.entry, margin_per_lot=source.margin_per_lot) == (
        source
    )
    assert result.spec.model_dump(exclude={"tick_value"}) == source.spec.model_dump(exclude={"tick_value"})


# --- ordre de recette ----------------------------------------------------------------------------------------------


def test_an_acceptance_order_keeps_the_minimum_at_the_worst_price() -> None:
    result = size_acceptance(prudent(request(risk_fraction=Decimal("0.03"))))
    assert isinstance(result, SizedEntry)
    assert result.volume_lots == SPEC.volume_min
    assert result.risk_amount == Decimal("2.002")


def test_an_acceptance_order_over_the_risk_at_the_worst_price_is_refused_not_reduced() -> None:
    # Le minimum passe au prix vu (1,80 USD) et dépasse au pire prix (2,002 USD) : refus, jamais une réduction.
    assert isinstance(size_acceptance(request()), SizedEntry)
    refusal = size_acceptance(prudent(request()))
    assert isinstance(refusal, SizingRefusal)
    assert refusal.rule_id == RULE_ACCEPTANCE_OVER_RISK


# --- propriétés ----------------------------------------------------------------------------------------------------


@st.composite
def cases(draw: st.DrawFn) -> tuple[SizingRequest, WorstPriceThresholds]:
    point = draw(st.sampled_from([Decimal("0.00001"), Decimal("0.01"), Decimal("1")]))
    tick_size = point * draw(st.sampled_from([1, 5, 25]))
    # Copie sans revalidation, plus rapide : chaque valeur tirée respecte déjà les bornes du contrat.
    spec = SPEC.model_copy(
        update={
            "point": point,
            "tick_size": tick_size,
            "tick_value": Decimal(draw(st.integers(min_value=1, max_value=10_000))).scaleb(-2),
        }
    )
    side = draw(st.sampled_from(list(Side)))
    entry = point * draw(st.integers(min_value=100_000, max_value=10_000_000))  # hors du pas aussi
    gap = point * draw(st.integers(min_value=1, max_value=50_000))
    source = request(
        spec=spec,
        side=side,
        entry=entry,
        stop=entry - gap if side is Side.BUY else entry + gap,
        sizing_capital=Decimal(draw(st.integers(min_value=1, max_value=1_000_000))),
        trading_capital=Decimal(1_000_000),
        margin_per_lot=Decimal(draw(st.integers(min_value=1, max_value=10_000))),
        cost_per_lot=Decimal(draw(st.integers(min_value=0, max_value=1_000))).scaleb(-2),
    )
    thresholds = WorstPriceThresholds(
        tolerance_points=draw(st.integers(min_value=1, max_value=100)),
        tick_value_reserve=Decimal(draw(st.integers(min_value=0, max_value=100))).scaleb(-4),
    )
    return source, thresholds


@settings(max_examples=2_000, deadline=None)
@given(case=cases(), part=st.integers(min_value=0, max_value=100))
def test_no_permitted_price_risks_more_than_the_approved_amount(
    case: tuple[SizingRequest, WorstPriceThresholds], part: int
) -> None:
    source, thresholds = case
    bounded = at_worst_price(source, thresholds=thresholds)
    if isinstance(bounded, SizingRefusal):
        return
    reach = abs(bounded.entry - source.entry)
    assert reach <= thresholds.tolerance_points * source.spec.point
    sized = size_entry(bounded)
    if isinstance(sized, SizingRefusal):
        return
    toward = Decimal(part) / 100 * (bounded.entry - source.entry)
    filled = source.entry + toward  # n'importe quel prix entre le prix vu et le pire prix
    loss_per_lot = abs(filled - source.stop) / source.spec.tick_size * source.spec.tick_value + source.cost_per_lot
    slack = Decimal("1e-15")  # arrondi du 28e chiffre de Decimal, sans effet sur un montant
    assert sized.volume_lots * loss_per_lot <= sized.risk_amount + slack


@settings(max_examples=2_000, deadline=None)
@given(case=cases())
def test_the_prudent_size_is_never_larger(case: tuple[SizingRequest, WorstPriceThresholds]) -> None:
    source, thresholds = case
    bounded = at_worst_price(source, thresholds=thresholds)
    if isinstance(bounded, SizingRefusal):
        return
    before, after = size_entry(source), size_entry(bounded)
    if isinstance(after, SizedEntry):
        assert isinstance(before, SizedEntry)
        assert after.volume_lots <= before.volume_lots


# --- type d'ordre --------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", list(ExecutionMode))
@pytest.mark.parametrize("order_type", list(OrderType))
def test_only_a_market_order_with_an_applied_deviation_may_enter(order_type: OrderType, mode: ExecutionMode) -> None:
    check = check_entry_order_type(order_type=order_type, execution_mode=mode)
    allowed = order_type is OrderType.MARKET and mode in {ExecutionMode.INSTANT, ExecutionMode.REQUEST}
    assert check.passed is allowed
    assert check.rule_id == RULE_ORDER_TYPE
    assert bool(check.detail) is not allowed


@pytest.mark.parametrize("mode", list(ExecutionMode))
def test_a_limit_entry_is_refused_by_its_named_hypothesis(mode: ExecutionMode) -> None:
    assert LIMIT_FILL_HYPOTHESIS in check_entry_order_type(order_type=OrderType.LIMIT, execution_mode=mode).detail


# --- seuils --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("points", "reserve"), [(0, "0.001"), (-1, "0.001"), (101, "0.001"), (20, "-0.001"), (20, "0.011")]
)
def test_thresholds_out_of_bounds_are_refused(points: int, reserve: str) -> None:
    with pytest.raises(ValueError, match="hors bornes"):
        WorstPriceThresholds(tolerance_points=points, tick_value_reserve=Decimal(reserve))


def test_the_thresholds_have_no_default_value() -> None:
    # ADR 0050, point 10 : les valeurs vivent dans la configuration ou le mandat, jamais dans le code.
    assert all(field.default is dataclasses.MISSING for field in dataclasses.fields(WorstPriceThresholds))
    assert inspect.signature(at_worst_price).parameters["thresholds"].default is inspect.Parameter.empty


def test_no_text_presents_the_worst_price_as_a_broker_promise() -> None:
    assert "garanti" not in inspect.getsource(worst_price).lower()
