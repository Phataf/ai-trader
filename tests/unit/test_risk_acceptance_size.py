"""Règle T1 (accordée par le propriétaire, V25) : une intention ACCEPTANCE_TEST a pour taille le volume minimal du
symbole, en démo et sur le terminal R seulement (H-ACCOUNT-R-REF ; A observe et ne trade jamais).

Elle n'est acceptée que si le Risk Engine admet ce minimum sous le risque et la marge du mandat ; sinon, refus. Jamais
au-dessus du minimum, jamais d'arrondi vers le haut ; minimum inconnu, refus. Aucune autre stratégie n'est touchée.
"""

from __future__ import annotations

import inspect
from decimal import Decimal
from typing import Any

import pytest

from tests.factories import intent, mandate, strategy, symbol_spec
from tests.unit.test_risk_engine import _failed, context, engine
from tests.unit.test_risk_rules import ledger
from traderia.control.risk import sizing
from traderia.control.risk.sizing import (
    ACCEPTANCE_ACCOUNT,
    RULE_ACCEPTANCE_MIN_UNKNOWN,
    RULE_ACCEPTANCE_OVER_MARGIN,
    RULE_ACCEPTANCE_OVER_RISK,
    RULE_ACCEPTANCE_SCOPE,
    SizedEntry,
    SizingRefusal,
    SizingRequest,
    size_acceptance,
)
from traderia.core.contracts import AssetClass, RiskDecisionStatus, Side
from traderia.core.contracts.enums import Approach

pytestmark = pytest.mark.unit

R = "xm-demo-r"
SPEC = symbol_spec(asset_class=AssetClass.METAL, tick_value=Decimal("0.01"), account_ref=R)


def acceptance_intent(**over: Any) -> Any:
    return intent(**{"account_ref": R, "source": strategy(Approach.ACCEPTANCE_TEST), **over})


def r_context(**over: Any) -> Any:
    base: dict[str, Any] = {
        "mandate": mandate(account_refs=(R,), allowed_approaches=(Approach.DETERMINISTIC, Approach.ACCEPTANCE_TEST)),
        "ledger": ledger(account_ref=R),
        "spec": SPEC,
    }
    return context(**{**base, **over})


# --- moteur : taille au minimum, sinon refus -----------------------------------------------------------------------


def test_the_hypothesis_names_terminal_r() -> None:
    assert ACCEPTANCE_ACCOUNT == R


def test_an_acceptance_intent_is_sized_at_the_symbol_minimum() -> None:
    decision = engine().evaluate(acceptance_intent(), r_context())
    assert decision.status is RiskDecisionStatus.APPROVED
    assert decision.volume_lots == SPEC.volume_min  # 0,01 lot ; le risque permettrait 0,09
    assert decision.risk_amount == SPEC.volume_min * Decimal("20.15")
    assert decision.margin_required == SPEC.volume_min * Decimal("100")
    assert not _failed(decision)


@pytest.mark.parametrize("minimum", ["0.01", "0.02", "0.05"])
def test_never_above_the_minimum_even_when_the_risk_would_allow_more(minimum: str) -> None:
    spec = symbol_spec(
        asset_class=AssetClass.METAL, tick_value=Decimal("0.01"), account_ref=R, volume_min=Decimal(minimum)
    )
    decision = engine().evaluate(acceptance_intent(), r_context(spec=spec))
    assert decision.volume_lots == Decimal(minimum)


def test_a_minimum_over_the_mandate_risk_is_refused_never_raised() -> None:
    # Valeur du tick 1 : 2015 USD au stop par lot, 20,15 USD au minimum, pour 2 USD permis.
    spec = symbol_spec(asset_class=AssetClass.METAL, account_ref=R)
    decision = engine().evaluate(acceptance_intent(), r_context(spec=spec))
    assert decision.status is RiskDecisionStatus.REJECTED
    assert _failed(decision) == {RULE_ACCEPTANCE_OVER_RISK}
    assert decision.volume_lots is None


def test_a_smaller_requested_risk_can_refuse_the_minimum() -> None:
    decision = engine().evaluate(acceptance_intent(requested_risk_fraction=Decimal("0.001")), r_context())
    assert _failed(decision) == {RULE_ACCEPTANCE_OVER_RISK}  # 0,10 USD permis, 0,2015 au minimum


def test_a_minimum_over_the_permitted_margin_is_refused() -> None:
    decision = engine().evaluate(acceptance_intent(), r_context(margin_per_lot=Decimal("6000")))
    assert _failed(decision) == {RULE_ACCEPTANCE_OVER_MARGIN}  # 60 USD au minimum, 50 permis


def test_the_open_risk_room_also_bounds_the_minimum() -> None:
    decision = engine().evaluate(acceptance_intent(), r_context(ledger=ledger(account_ref=R, open_risk=Decimal("2.9"))))
    assert _failed(decision) == {RULE_ACCEPTANCE_OVER_RISK}  # 0,10 USD de place, 0,2015 au minimum


@pytest.mark.parametrize("account", ["xm-demo-a", "xm-demo-b"])
def test_only_terminal_r_takes_acceptance_orders(account: str) -> None:
    decision = engine().evaluate(
        acceptance_intent(account_ref=account),
        r_context(
            mandate=mandate(
                account_refs=(account,), allowed_approaches=(Approach.DETERMINISTIC, Approach.ACCEPTANCE_TEST)
            ),
            ledger=ledger(account_ref=account),
            spec=symbol_spec(asset_class=AssetClass.METAL, tick_value=Decimal("0.01"), account_ref=account),
        ),
    )
    assert decision.status is RiskDecisionStatus.REJECTED
    assert RULE_ACCEPTANCE_SCOPE in _failed(decision)
    assert decision.volume_lots is None


def test_another_strategy_is_untouched_on_the_same_bench() -> None:
    decision = engine().evaluate(intent(account_ref=R), r_context())
    assert decision.status is RiskDecisionStatus.APPROVED
    assert decision.volume_lots == Decimal("0.09")  # dimensionnement ordinaire, inchangé


# --- dimensionnement pur -------------------------------------------------------------------------------------------


def request(**over: Any) -> SizingRequest:
    base: dict[str, Any] = {
        "spec": SPEC,
        "side": Side.BUY,
        "entry": Decimal("4550.25"),
        "stop": Decimal("4530.10"),
        "sizing_capital": Decimal("100"),
        "trading_capital": Decimal("100"),
        "risk_fraction": Decimal("0.02"),
        "max_margin_fraction": Decimal("0.5"),
        "margin_used": Decimal("0"),
        "margin_per_lot": Decimal("100"),
    }
    return SizingRequest(**{**base, **over})


def test_the_pure_rule_returns_exactly_the_minimum() -> None:
    sized = size_acceptance(request())
    assert isinstance(sized, SizedEntry)
    assert sized.volume_lots == SPEC.volume_min
    assert sized.risk_amount == SPEC.volume_min * sized.loss_per_lot


def test_an_unknown_minimum_is_refused() -> None:
    unknown = SPEC.model_copy(update={"volume_min": Decimal(0)})  # hors validation : garde de l'appelant
    refused = size_acceptance(request(spec=unknown))
    assert isinstance(refused, SizingRefusal)
    assert refused.rule_id == RULE_ACCEPTANCE_MIN_UNKNOWN


def test_a_minimum_above_the_maximum_is_refused() -> None:
    odd = SPEC.model_copy(update={"volume_min": Decimal("60")})
    refused = size_acceptance(request(spec=odd))
    assert isinstance(refused, SizingRefusal)
    assert refused.rule_id == RULE_ACCEPTANCE_MIN_UNKNOWN


def test_a_minimum_off_the_step_is_used_as_is_never_rounded_up() -> None:
    odd = SPEC.model_copy(update={"volume_min": Decimal("0.015")})
    sized = size_acceptance(request(spec=odd))
    assert isinstance(sized, SizedEntry)
    assert sized.volume_lots == Decimal("0.015")


@pytest.mark.parametrize(
    ("over", "rule_id"),
    [
        ({"stop": Decimal("4560")}, sizing.RULE_STOP_SIDE),
        ({"margin_per_lot": Decimal(0)}, sizing.RULE_MARGIN_UNKNOWN),
        ({"sizing_capital": Decimal(0)}, sizing.RULE_NO_CAPITAL),
        ({"risk_cap": Decimal(0)}, sizing.RULE_NO_RISK_ROOM),
        ({"margin_used": Decimal(50)}, RULE_ACCEPTANCE_OVER_MARGIN),
    ],
)
def test_the_input_checks_of_ordinary_sizing_still_apply(over: dict[str, Any], rule_id: str) -> None:
    refused = size_acceptance(request(**over))
    assert isinstance(refused, SizingRefusal)
    assert refused.rule_id == rule_id


def test_ordinary_sizing_code_is_unchanged() -> None:
    """``size_entry`` n'appelle pas la règle T1 : aucune autre stratégie n'est touchée."""
    assert "acceptance" not in inspect.getsource(sizing.size_entry).lower()
