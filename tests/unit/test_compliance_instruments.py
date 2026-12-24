"""Compliance Engine : les expositions se comparent par instrument déclaré, jamais par nom MT5.

Un même instrument porte deux noms (``XAUUSD`` et ``XAUUSD#``) ; deux noms proches peuvent désigner deux instruments. Un
symbole non déclaré est inconnu : dans le compte jugé il refuse, sur un autre compte il avertit en démo.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW, intent
from tests.unit.test_compliance_engine import context, engine
from tests.unit.test_compliance_rules import POLICY, position
from traderia.control.compliance import rules
from traderia.control.compliance.instruments import DeclaredInstruments
from traderia.control.compliance.rules import IntentFootprint, RestingOpening
from traderia.core.contracts import CheckResult, ComplianceDecision, ComplianceStatus, Side, TradeIntent, TradingMode

pytestmark = pytest.mark.unit

A, B = "xm-demo-a", "xm-demo-b"
NAME, SECOND_NAME = "XAUUSD", "XAUUSD#"
GOLD, SILVER = "metal:XAU/USD", "metal:XAG/USD"
COMMAND = UUID("01890000-0000-7000-8000-0000000000c1")
TWO_NAMES = DeclaredInstruments({A: {NAME: GOLD, SECOND_NAME: GOLD}, B: {NAME: GOLD, SECOND_NAME: GOLD}})
TWO_INSTRUMENTS = DeclaredInstruments({A: {NAME: GOLD, SECOND_NAME: SILVER}, B: {NAME: GOLD, SECOND_NAME: SILVER}})
ONE_NAME = DeclaredInstruments({A: {NAME: GOLD}, B: {NAME: GOLD}})
GAIN, LOSS = Decimal("3"), Decimal("-2")


def buy(**over: Any) -> TradeIntent:
    return intent(account_ref=A, symbol=NAME, **over)


def sell(**over: Any) -> TradeIntent:
    return buy(side=Side.SELL, stop_loss=Decimal("4570"), take_profit=Decimal("4500"), **over)


def judged(i: TradeIntent, instruments: DeclaredInstruments = TWO_NAMES, **over: Any) -> ComplianceDecision:
    return engine().evaluate(i, context(i, instruments=instruments, **over))


def failed(decision: ComplianceDecision) -> set[str]:
    return {check.rule_id for check in decision.checks if not check.passed}


def result(decision: ComplianceDecision, rule_id: str) -> CheckResult:
    (check,) = [c for c in decision.checks if c.rule_id == rule_id]
    return check


def warns(check: CheckResult) -> bool:
    return check.passed and check.detail.startswith("avertissement")


# --- même compte, deux noms, un instrument ----------------------------------------------------------------------------


def test_an_opposite_position_under_another_name_is_refused() -> None:
    held = position(symbol=SECOND_NAME, side=Side.BUY)
    assert failed(judged(sell(), positions=(held,))) == {rules.RULE_SAME_ACCOUNT_HEDGING}


def test_an_opposite_resting_order_under_another_name_is_refused() -> None:
    resting = RestingOpening(symbol=SECOND_NAME, side=Side.BUY)
    assert failed(judged(sell(), resting_orders=(resting,))) == {rules.RULE_SAME_ACCOUNT_HEDGING}


def test_adding_to_a_losing_position_under_another_name_is_refused() -> None:
    held = position(symbol=SECOND_NAME, side=Side.BUY, profit=LOSS)
    assert failed(judged(buy(), positions=(held,))) == {rules.RULE_AVERAGING_DOWN}


def test_adding_to_a_winning_position_under_another_name_stays_allowed() -> None:
    held = position(symbol=SECOND_NAME, side=Side.BUY, profit=GAIN)
    assert judged(buy(), positions=(held,)).status is ComplianceStatus.ALLOWED


@pytest.mark.parametrize(("seconds", "refused"), [(10, True), (31, False)])
def test_the_same_intent_under_another_name_is_a_duplicate_inside_the_window(seconds: int, refused: bool) -> None:
    seen = IntentFootprint.of(
        intent(
            account_ref=A,
            symbol=SECOND_NAME,
            created_at=NOW - timedelta(seconds=seconds),
            expires_at=NOW + timedelta(seconds=50),
        )
    )
    assert failed(judged(buy(), recent_intents=(seen,))) == ({rules.RULE_DUPLICATE} if refused else set())


def test_an_entry_without_outcome_refuses_under_any_name() -> None:
    assert failed(judged(buy(), unsettled_entries=(COMMAND,))) == {rules.RULE_SAME_ACCOUNT_HEDGING}


# --- deux noms proches, deux instruments ------------------------------------------------------------------------------


@pytest.mark.parametrize("side", list(Side))
@pytest.mark.parametrize("profit", [GAIN, LOSS])
def test_two_close_names_declared_as_two_instruments_have_no_link(side: Side, profit: Decimal) -> None:
    held = position(symbol=SECOND_NAME, side=side, profit=profit)
    decision = judged(
        buy(),
        TWO_INSTRUMENTS,
        positions=(held,),
        resting_orders=(RestingOpening(symbol=SECOND_NAME, side=side),),
        recent_intents=(IntentFootprint.of(intent(account_ref=A, symbol=SECOND_NAME)),),
        other_accounts={B: (held,)},
    )
    assert decision.status is ComplianceStatus.ALLOWED
    assert not [check for check in decision.checks if warns(check)]


def test_the_declaration_of_the_account_holding_the_position_prevails() -> None:
    """Même nom MT5 sur les deux comptes, instruments différents ; puis deux noms étrangers, un seul instrument."""
    held = position(symbol=NAME, side=Side.SELL)
    apart = DeclaredInstruments({A: {NAME: GOLD}, B: {NAME: SILVER}})
    assert not result(judged(buy(), apart, other_accounts={B: (held,)}), rules.RULE_INTER_ACCOUNT).detail
    together = DeclaredInstruments({A: {NAME: GOLD}, B: {"GOLD.x": GOLD}})
    abroad = position(symbol="GOLD.x", side=Side.SELL)
    assert warns(result(judged(buy(), together, other_accounts={B: (abroad,)}), rules.RULE_INTER_ACCOUNT))


# --- l'inconnu --------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("declared", [{}, {A: {}}, {B: {NAME: GOLD}}, {A: {SECOND_NAME: GOLD}}])
def test_a_symbol_not_declared_for_this_account_is_refused(declared: dict[str, dict[str, str]]) -> None:
    decision = judged(buy(), DeclaredInstruments(declared))
    assert decision.status is ComplianceStatus.REJECTED
    assert NAME in result(decision, rules.RULE_INSTRUMENT).detail
    assert rules.RULE_INSTRUMENT in failed(decision)


@pytest.mark.parametrize("side", list(Side))
@pytest.mark.parametrize("profit", [GAIN, LOSS])
@pytest.mark.parametrize("resting", [False, True], ids=["position", "resting-order"])
def test_an_unknown_instrument_held_in_the_account_refuses_whatever_its_side(
    side: Side, profit: Decimal, resting: bool
) -> None:
    held = position(symbol=SECOND_NAME, side=side, profit=profit)
    pieces: dict[str, Any] = (
        {"resting_orders": (RestingOpening(symbol=SECOND_NAME, side=side),)} if resting else {"positions": (held,)}
    )
    decision = judged(buy(), ONE_NAME, **pieces)
    assert decision.status is ComplianceStatus.REJECTED
    assert rules.RULE_INSTRUMENT in failed(decision)


@pytest.mark.parametrize(
    ("missing", "refusing"),
    [
        (("positions",), {rules.RULE_SAME_ACCOUNT_HEDGING, rules.RULE_AVERAGING_DOWN}),
        (("resting_orders",), {rules.RULE_SAME_ACCOUNT_HEDGING}),
        (("unsettled_entries",), {rules.RULE_SAME_ACCOUNT_HEDGING}),
        (("positions", "resting_orders"), {rules.RULE_SAME_ACCOUNT_HEDGING, rules.RULE_AVERAGING_DOWN}),
    ],
)
def test_an_unread_piece_of_the_account_is_refused_by_the_rules_that_need_it(
    missing: tuple[str, ...], refusing: set[str]
) -> None:
    """La décision reste un refus, sans la règle de l'instrument : elle juge ce qui est lu."""
    unread: dict[str, Any] = dict.fromkeys(missing)
    decision = judged(buy(), **unread)
    assert decision.status is ComplianceStatus.REJECTED
    assert failed(decision) == refusing


@pytest.mark.parametrize("missing", ["positions", "resting_orders"])
def test_an_unknown_instrument_is_still_named_when_the_other_piece_is_unread(missing: str) -> None:
    pieces: dict[str, Any] = {
        "positions": (position(symbol=SECOND_NAME, side=Side.BUY, profit=GAIN),),
        "resting_orders": (RestingOpening(symbol=SECOND_NAME, side=Side.BUY),),
        missing: None,
    }
    found = result(judged(buy(), ONE_NAME, **pieces), rules.RULE_INSTRUMENT)
    assert not found.passed and SECOND_NAME in found.detail


def test_an_unknown_instrument_is_never_no_link_for_the_rules_of_the_account() -> None:
    """Chaque règle refuse seule, sans compter sur celle de l'instrument."""
    opposite = position(symbol=SECOND_NAME, side=Side.SELL, profit=GAIN)
    losing = position(symbol=SECOND_NAME, side=Side.BUY, profit=LOSS)
    assert rules.RULE_SAME_ACCOUNT_HEDGING in failed(judged(buy(), ONE_NAME, positions=(opposite,)))
    assert rules.RULE_AVERAGING_DOWN in failed(judged(buy(), ONE_NAME, positions=(losing,)))
    seen = IntentFootprint.of(intent(account_ref=A, symbol=SECOND_NAME))
    assert rules.RULE_DUPLICATE in failed(judged(buy(), ONE_NAME, recent_intents=(seen,)))


# --- entre comptes : avertir en démo, refuser ailleurs ----------------------------------------------------------------


def in_real(rule: str, i: TradeIntent, instruments: DeclaredInstruments, others: Any) -> CheckResult:
    """La fonction de la règle, au mode réel : aucune intention réelle n'est construite."""
    if rule == rules.RULE_INTER_ACCOUNT:
        return rules.check_inter_account_opposite(
            intent=i, other_accounts=others, mode=TradingMode.REAL, policy=POLICY, instruments=instruments
        )
    return rules.check_inter_account_averaging_down(
        intent=i, other_accounts=others, mode=TradingMode.REAL, instruments=instruments
    )


@pytest.mark.parametrize(
    ("rule", "side", "profit"),
    [(rules.RULE_INTER_ACCOUNT, Side.SELL, GAIN), (rules.RULE_INTER_AVERAGING, Side.BUY, LOSS)],
    ids=["opposite", "averaging-down"],
)
def test_a_linked_position_of_another_account_warns_in_demo_and_refuses_in_real(
    rule: str, side: Side, profit: Decimal
) -> None:
    others = {B: (position(symbol=SECOND_NAME, side=side, profit=profit),)}
    with capture_logs() as logs:
        decision = judged(buy(), other_accounts=others)
    assert decision.status is ComplianceStatus.ALLOWED
    found = result(decision, rule)
    assert warns(found) and B in found.detail
    (entry,) = [item for item in logs if item["event"] == "compliance_decision"]
    assert entry["warnings"] == [rule]
    assert not in_real(rule, buy(), TWO_NAMES, others).passed


@pytest.mark.parametrize("rule", [rules.RULE_INTER_ACCOUNT, rules.RULE_INTER_AVERAGING])
def test_a_winning_position_of_the_same_side_on_another_account_is_silent(rule: str) -> None:
    others = {B: (position(symbol=SECOND_NAME, side=Side.BUY, profit=GAIN),)}
    assert not result(judged(buy(), other_accounts=others), rule).detail
    assert in_real(rule, buy(), TWO_NAMES, others).passed


@pytest.mark.parametrize("rule", [rules.RULE_INTER_ACCOUNT, rules.RULE_INTER_AVERAGING])
def test_unread_positions_of_the_other_accounts_warn_in_demo_and_refuse_in_real(rule: str) -> None:
    decision = judged(buy(), other_accounts=None)
    assert decision.status is ComplianceStatus.ALLOWED and warns(result(decision, rule))
    assert not in_real(rule, buy(), TWO_NAMES, None).passed


@pytest.mark.parametrize("side", list(Side))
def test_an_unknown_instrument_on_another_account_warns_in_demo_and_refuses_in_real(side: Side) -> None:
    others = {B: (position(symbol=SECOND_NAME, side=side, profit=GAIN),)}
    decision = judged(buy(), ONE_NAME, other_accounts=others)
    assert decision.status is ComplianceStatus.ALLOWED
    found = result(decision, rules.RULE_INTER_ACCOUNT)
    assert warns(found) and "inconnu" in found.detail and B in found.detail
    assert not in_real(rules.RULE_INTER_ACCOUNT, buy(), ONE_NAME, others).passed


def test_the_judged_account_is_never_another_account() -> None:
    own = {A: (position(symbol=NAME, side=Side.SELL),), B: ()}
    decision = judged(buy(), other_accounts=own)
    assert decision.status is ComplianceStatus.ALLOWED
    assert not [check for check in decision.checks if warns(check)]
