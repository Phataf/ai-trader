"""Le plus petit des trois capitaux (ADR 0021 et 0050) : l'équité du compte ne peut que réduire la taille."""

from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.unit.test_risk_rules import ledger
from traderia.control.risk.capitals import RULE_ACCOUNT_EQUITY, PrudentCapitals, prudent_capitals
from traderia.control.risk.sizing import SizingRefusal
from traderia.core.contracts import SizingBase, SizingRules

pytestmark = pytest.mark.unit

RULES = SizingRules()  # plafond : une fois le capital de référence
amounts = st.integers(min_value=1, max_value=1_000_000).map(lambda units: Decimal(units).scaleb(-2))


def test_an_account_below_the_ledger_lowers_both_capitals() -> None:
    result = prudent_capitals(account_equity=Decimal("50"), ledger=ledger(), rules=RULES)
    assert result == PrudentCapitals(trading=Decimal("50"), sizing=Decimal("50"))


@pytest.mark.parametrize("equity", [Decimal("100"), Decimal("1000")])
def test_an_account_at_or_above_the_ledger_changes_nothing(equity: Decimal) -> None:
    result = prudent_capitals(account_equity=equity, ledger=ledger(), rules=RULES)
    assert result == PrudentCapitals(trading=Decimal("100"), sizing=Decimal("100"))


def test_the_ledger_reserve_comes_out_of_the_account_equity() -> None:
    reserved = ledger(reserve=Decimal("20"), capital_start=Decimal("120"), peak_performance_equity=Decimal("120"))
    result = prudent_capitals(account_equity=Decimal("70"), ledger=reserved, rules=RULES)
    assert result == PrudentCapitals(trading=Decimal("50"), sizing=Decimal("50"))


def test_a_reserve_above_the_equity_leaves_no_capital_never_a_negative_one() -> None:
    reserved = ledger(reserve=Decimal("20"), capital_start=Decimal("120"), peak_performance_equity=Decimal("120"))
    result = prudent_capitals(account_equity=Decimal("10"), ledger=reserved, rules=RULES)
    assert result == PrudentCapitals(trading=Decimal("0"), sizing=Decimal("0"))


@pytest.mark.parametrize("equity", [None, Decimal("0"), Decimal("-1"), Decimal("NaN"), Decimal("Infinity")])
def test_an_unusable_account_equity_is_a_refusal(equity: Decimal | None) -> None:
    result = prudent_capitals(account_equity=equity, ledger=ledger(), rules=RULES)
    assert isinstance(result, SizingRefusal)
    assert result.rule_id == RULE_ACCOUNT_EQUITY


@settings(max_examples=1_000, deadline=None)
@given(equity=amounts, start=amounts, base=st.sampled_from(list(SizingBase)), multiple=st.integers(1, 10))
def test_the_result_never_exceeds_any_of_the_three(
    equity: Decimal, start: Decimal, base: SizingBase, multiple: int
) -> None:
    peak = max(start, Decimal("100"))  # le contrat exige un plus haut au moins égal à la référence
    state = ledger(capital_start=start, sizing_capital=start, peak_performance_equity=peak)
    rules = SizingRules(base=base, cap_multiple=Decimal(multiple))
    result = prudent_capitals(account_equity=equity, ledger=state, rules=rules)
    assert isinstance(result, PrudentCapitals)
    assert Decimal("0") <= result.sizing <= result.trading <= min(equity, state.trading_capital)
    assert result.sizing <= state.sizing_capital
    if base is not SizingBase.CURRENT_CAPITAL:
        assert result.sizing <= state.capital_reference * multiple
