"""Dimensionnement du Risk Engine : AC1-16 et AC1-33 en tests de propriétés (10 000 cas chacun)."""

from __future__ import annotations

import dataclasses
from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.factories import symbol_spec
from traderia.control.risk.sizing import (
    RULE_BELOW_MIN_VOLUME,
    RULE_MARGIN_UNKNOWN,
    RULE_NO_CAPITAL,
    RULE_NO_MARGIN_ROOM,
    RULE_NO_RISK_ROOM,
    RULE_STOP_SIDE,
    RULE_TICK_VALUE,
    SizedEntry,
    SizingRefusal,
    SizingRequest,
    floor_to_step,
    size_entry,
    sizing_capital,
)
from traderia.core.contracts import Side, SizingBase, SizingRules

CASES = settings(max_examples=10_000, deadline=None)
REFERENCE = Decimal("100")
BASE_SPEC = symbol_spec()


def _dec(units: int, exponent: int) -> Decimal:
    return Decimal(units).scaleb(-exponent)


steps = st.sampled_from([Decimal("0.01"), Decimal("0.1"), Decimal("1")])
amounts = st.integers(min_value=0, max_value=1_000_000).map(lambda u: _dec(u, 2))  # 0 à 10 000
fractions = st.integers(min_value=1, max_value=5000).map(lambda u: _dec(u, 4))  # 0,0001 à 0,5


@st.composite
def requests(draw: st.DrawFn) -> tuple[SizingRequest, Decimal]:
    step = draw(steps)
    volume_min = step * draw(st.integers(min_value=1, max_value=10))
    volume_max = volume_min + step * draw(st.integers(min_value=0, max_value=10_000))
    # Copie sans revalidation, plus rapide : chaque valeur tirée respecte déjà les bornes du contrat.
    spec = BASE_SPEC.model_copy(
        update={
            "tick_size": draw(st.sampled_from([Decimal("0.00001"), Decimal("0.01"), Decimal("0.1"), Decimal("1")])),
            "tick_value": draw(st.integers(min_value=1, max_value=100_000).map(lambda u: _dec(u, 3))),
            "volume_min": volume_min,
            "volume_max": volume_max,
            "volume_step": step,
        }
    )
    side = draw(st.sampled_from(list(Side)))
    entry = draw(st.integers(min_value=1_000, max_value=10_000_000).map(lambda u: _dec(u, 3)))
    distance = spec.tick_size * draw(st.integers(min_value=1, max_value=50_000))
    stop = entry - distance if side is Side.BUY else entry + distance
    if stop <= 0:
        stop = entry + distance
        side = Side.SELL
    trading_capital = draw(amounts)
    capital = sizing_capital(
        trading_capital=trading_capital,
        capital_reference=REFERENCE,
        rules=SizingRules(base=draw(st.sampled_from(list(SizingBase)))),
    )
    mandate_risk = draw(fractions)
    request = SizingRequest(
        spec=spec,
        side=side,
        entry=entry,
        stop=stop,
        sizing_capital=capital,
        trading_capital=trading_capital,
        risk_fraction=min(draw(fractions), mandate_risk),
        max_margin_fraction=Decimal("0.5"),
        margin_used=draw(amounts) / 10,
        margin_per_lot=draw(st.integers(min_value=1, max_value=1_000_000).map(lambda u: _dec(u, 2))),
        cost_per_lot=draw(amounts) / 100,
        risk_cap=draw(st.none() | amounts),
    )
    return request, mandate_risk


@pytest.mark.property
@pytest.mark.slow
@CASES
@given(requests())
def test_ac1_16_risk_volume_and_margin_stay_within_the_mandate(case: tuple[SizingRequest, Decimal]) -> None:
    request, mandate_risk = case
    result = size_entry(request)
    if isinstance(result, SizingRefusal):
        return
    spec = request.spec
    assert result.risk_amount <= request.sizing_capital * mandate_risk
    assert result.risk_amount <= request.sizing_capital * request.risk_fraction
    if request.risk_cap is not None:
        assert result.risk_amount <= request.risk_cap
    assert result.volume_lots % spec.volume_step == 0
    assert spec.volume_min <= result.volume_lots <= spec.volume_max
    assert request.margin_used + result.margin_required <= request.trading_capital * Decimal("0.5")
    assert request.sizing_capital <= request.trading_capital


@pytest.mark.property
@pytest.mark.slow
@CASES
@given(
    requests(),
    st.integers(min_value=1, max_value=10).map(Decimal),
    st.integers(min_value=0, max_value=1_000_000).map(lambda u: _dec(u, 2)),
)
def test_ac1_33_capital_beyond_the_cap_never_increases_the_size(
    case: tuple[SizingRequest, Decimal], cap_multiple: Decimal, extra: Decimal
) -> None:
    request, _ = case
    rules = SizingRules(base=SizingBase.CAPPED_CAPITAL, cap_multiple=cap_multiple)
    cap = REFERENCE * cap_multiple
    at_cap = sizing_capital(trading_capital=cap, capital_reference=REFERENCE, rules=rules)
    beyond = sizing_capital(trading_capital=cap + extra, capital_reference=REFERENCE, rules=rules)
    assert at_cap == beyond == cap
    # Même marge disponible : seul le capital de dimensionnement est en jeu.
    margin_capital = max(request.trading_capital, cap + extra)
    small = size_entry(dataclasses.replace(request, sizing_capital=at_cap, trading_capital=margin_capital))
    large = size_entry(dataclasses.replace(request, sizing_capital=beyond, trading_capital=margin_capital))
    assert small == large


@pytest.mark.property
@settings(max_examples=2_000, deadline=None)  # propriété d'appoint, hors critère d'acceptation
@given(requests(), st.integers(min_value=1, max_value=1000))
def test_a_wider_stop_never_increases_the_risk_taken(case: tuple[SizingRequest, Decimal], ticks: int) -> None:
    request, _ = case
    widen = request.spec.tick_size * ticks
    wider_stop = request.stop - widen if request.side is Side.BUY else request.stop + widen
    if wider_stop <= 0:
        return
    narrow = size_entry(request)
    wide = size_entry(dataclasses.replace(request, stop=wider_stop))
    if isinstance(wide, SizedEntry):
        assert isinstance(narrow, SizedEntry)
        assert wide.volume_lots <= narrow.volume_lots


def test_the_request_carries_no_target_deadline_or_loss_history() -> None:
    """AC1-33 : ni objectif, ni échéance, ni série de pertes ne peuvent entrer dans le calcul de la taille."""
    names = {field.name for field in dataclasses.fields(SizingRequest)}
    forbidden = ("target", "deadline", "cycle", "goal", "loss_streak", "consecutive", "remaining_days")
    assert not [name for name in names if any(word in name for word in forbidden)]


def _request(**over: object) -> SizingRequest:
    base = SizingRequest(
        spec=symbol_spec(),  # XAUUSD : tick 0,01 = 1 USD par lot ; minimum 0,01
        side=Side.BUY,
        entry=Decimal("2000"),
        stop=Decimal("1990"),
        sizing_capital=Decimal("100"),
        trading_capital=Decimal("100"),
        risk_fraction=Decimal("0.02"),
        max_margin_fraction=Decimal("0.5"),
        margin_used=Decimal("0"),
        margin_per_lot=Decimal("2000"),
    )
    return dataclasses.replace(base, **over)  # type: ignore[arg-type]


def test_xauusd_with_100_usd_abstains_rather_than_raising_risk_to_the_minimum() -> None:
    # 10 USD de stop = 1 000 USD par lot ; 2 USD de risque permettent 0,002 lot < 0,01 : abstention.
    result = size_entry(_request())
    assert isinstance(result, SizingRefusal)
    assert result.rule_id == RULE_BELOW_MIN_VOLUME


def test_a_feasible_entry_is_floored_to_the_step() -> None:
    result = size_entry(_request(stop=Decimal("1999.50"), risk_fraction=Decimal("0.1")))
    # 0,50 USD de stop = 50 USD par lot ; 10 USD de risque = 0,2 lot ; marge 0,2 x 2000 = 400 > 50 : réduit à 0,02.
    assert result == SizedEntry(
        volume_lots=Decimal("0.02"),
        risk_amount=Decimal("1.00"),
        margin_required=Decimal("40.00"),
        loss_per_lot=Decimal("50"),
    )


@pytest.mark.parametrize(
    ("over", "rule_id"),
    [
        ({"stop": Decimal("2010")}, RULE_STOP_SIDE),
        ({"stop": Decimal("2000")}, RULE_STOP_SIDE),
        ({"side": Side.SELL}, RULE_STOP_SIDE),
        ({"spec": symbol_spec(tick_value=Decimal("0"))}, RULE_TICK_VALUE),
        ({"margin_per_lot": Decimal("0")}, RULE_MARGIN_UNKNOWN),
        ({"sizing_capital": Decimal("0")}, RULE_NO_CAPITAL),
        ({"trading_capital": Decimal("-5")}, RULE_NO_CAPITAL),
        ({"risk_cap": Decimal("0")}, RULE_NO_RISK_ROOM),
        ({"margin_used": Decimal("50")}, RULE_NO_MARGIN_ROOM),
    ],
)
def test_each_missing_or_incoherent_input_refuses(over: dict[str, object], rule_id: str) -> None:
    result = size_entry(_request(**over))
    assert isinstance(result, SizingRefusal)
    assert result.rule_id == rule_id


@pytest.mark.parametrize(
    ("base", "trading", "expected"),
    [
        (SizingBase.CAPPED_CAPITAL, Decimal("250"), Decimal("100")),
        (SizingBase.CAPPED_CAPITAL, Decimal("60"), Decimal("60")),
        (SizingBase.CURRENT_CAPITAL, Decimal("250"), Decimal("250")),
        (SizingBase.REFERENCE_CAPITAL, Decimal("60"), Decimal("60")),
        (SizingBase.REFERENCE_CAPITAL, Decimal("250"), Decimal("100")),
        (SizingBase.CAPPED_CAPITAL, Decimal("-3"), Decimal("0")),
    ],
)
def test_sizing_capital_never_exceeds_trading_capital(base: SizingBase, trading: Decimal, expected: Decimal) -> None:
    rules = SizingRules(base=base)
    assert sizing_capital(trading_capital=trading, capital_reference=REFERENCE, rules=rules) == expected


def test_floor_to_step() -> None:
    assert floor_to_step(Decimal("0.0299"), Decimal("0.01")) == Decimal("0.02")
    assert floor_to_step(Decimal("-1"), Decimal("0.01")) == 0
