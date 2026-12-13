"""Assemblage du contexte de conformité (jalon 1.7) : une pièce absente, périmée ou étrangère reste absente, et la règle
concernée refuse. Aucune règle ni limite n'est changée ; tout est jugé ici par le vrai ``ComplianceEngine``."""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW, intent
from tests.unit.test_compliance_rules import POLICY, XAU, FakeBudget, position, risk
from tests.unit.test_risk_rules import tick
from traderia.control.compliance import rules
from traderia.control.compliance.assemble import (
    AssemblyLimits,
    ComplianceReadings,
    IntentHistory,
    compliance_context,
)
from traderia.control.compliance.engine import ComplianceContext, ComplianceEngine
from traderia.control.compliance.ports import BudgetAvailability
from traderia.core.contracts import AccountSnapshot, ComplianceStatus, DataOrigin, Side, TradeIntent, TradingMode

pytestmark = pytest.mark.unit

A, B = "xm-demo-a", "xm-demo-b"
LIMITS = AssemblyLimits(account_max_age_seconds=5, spec_max_age_seconds=60, clock_skew_seconds=2)
WINDOW = timedelta(seconds=POLICY.duplicate_intent_window_seconds)
FULL = BudgetAvailability(remaining={"system:TRADE": 60}, next_free_at=None)


def snapshot(**over: Any) -> AccountSnapshot:
    base: dict[str, Any] = dict(
        snapshot_id=uuid4(),
        captured_at=NOW,
        server_time=NOW,
        account_ref=A,
        mode=TradingMode.DEMO,
        trade_mode_raw=0,
        trade_mode_reported="DEMO",
        margin_mode_raw=2,
        margin_mode="RETAIL_HEDGING",
        login=12345678,
        server="Demo-Server-Test",
        currency="USD",
        leverage=100,
        balance=Decimal("100"),
        equity=Decimal("100"),
        margin=Decimal("0"),
        free_margin=Decimal("100"),
        trade_allowed=True,
        trade_expert=True,
        terminal_trade_allowed=True,
        terminal_connected=True,
        data_origin=DataOrigin.SIMULATED,
    )
    return AccountSnapshot.model_validate({**base, **over})


def history(*intents: TradeIntent, **over: Any) -> IntentHistory:
    base: dict[str, Any] = dict(since=NOW - WINDOW, intents=intents, commanded=frozenset())
    return IntentHistory(**{**base, **over})


def readings(i: TradeIntent, **over: Any) -> ComplianceReadings:
    base: dict[str, Any] = dict(
        spec=XAU,
        tick=tick(),
        account=snapshot(),
        other_accounts=(),
        history=history(i),
        risk_decision=risk(i.intent_id),
    )
    return ComplianceReadings(**{**base, **over})


def build(i: TradeIntent, others: frozenset[str] = frozenset(), **over: Any) -> ComplianceContext:
    return compliance_context(i, readings(i, **over), now=NOW, policy=POLICY, expected_others=others, limits=LIMITS)


def failed(i: TradeIntent, ctx: ComplianceContext) -> set[str]:
    decision = ComplianceEngine(budget=FakeBudget(FULL)).evaluate(i, ctx)
    assert (decision.status is ComplianceStatus.ALLOWED) == all(c.passed for c in decision.checks)
    return {c.rule_id for c in decision.checks if not c.passed}


def test_complete_readings_let_a_compliant_intent_through() -> None:
    i = intent()
    ctx = build(i)
    assert failed(i, ctx) == set()
    assert (ctx.positions, ctx.recent_intents, ctx.other_accounts) == ((), (), {})


@pytest.mark.parametrize(
    ("over", "refused"),
    [
        ({"spec": None}, rules.RULE_TRADE_MODE),
        ({"tick": None}, rules.RULE_STOPS_LEVEL),
        ({"account": None}, rules.RULE_AVERAGING_DOWN),
        ({"account": None}, rules.RULE_SAME_ACCOUNT_HEDGING),
        ({"history": None}, rules.RULE_DUPLICATE),
        ({"risk_decision": None}, rules.RULE_RISK_DECISION),
    ],
)
def test_an_absent_piece_stays_absent_and_its_rule_refuses(over: dict[str, Any], refused: str) -> None:
    i = intent()
    assert refused in failed(i, build(i, **over))


SPEC_CHANGES: list[dict[str, Any]] = [
    {"account_ref": B},
    {"symbol": "EURUSD"},
    {"data_origin": DataOrigin.EXTERNAL_HISTORICAL},
    {"captured_at": NOW - timedelta(seconds=61)},
    {"captured_at": NOW + timedelta(seconds=3)},
]


@pytest.mark.parametrize("change", SPEC_CHANGES)
def test_foreign_or_stale_symbol_terms_count_as_absent(change: dict[str, Any]) -> None:
    """Les règles ne comparent ni le symbole ni le compte : sans ce tri, elles jugeraient sur un autre instrument."""
    i = intent()
    ctx = build(i, spec=XAU.model_copy(update=change))
    assert ctx.spec is None
    assert rules.RULE_VOLUME in failed(i, ctx)


@pytest.mark.parametrize(
    "change", [{"account_ref": B}, {"symbol": "EURUSD"}, {"data_origin": DataOrigin.EXTERNAL_HISTORICAL}]
)
def test_a_foreign_price_counts_as_absent(change: dict[str, Any]) -> None:
    i = intent()
    ctx = build(i, tick=tick().model_copy(update=change))
    assert ctx.tick is None
    assert rules.RULE_STOPS_LEVEL in failed(i, ctx)


ACCOUNT_CHANGES: list[dict[str, Any]] = [
    {"account_ref": B},
    {"mode": TradingMode.REAL},
    {"data_origin": DataOrigin.EXTERNAL_HISTORICAL},
    {"captured_at": NOW - timedelta(seconds=6)},
    {"captured_at": NOW + timedelta(seconds=3)},
    {"terminal_connected": False},
]


@pytest.mark.parametrize("change", ACCOUNT_CHANGES)
def test_a_foreign_stale_or_blocked_account_leaves_its_positions_unknown(change: dict[str, Any]) -> None:
    i = intent()
    ctx = build(i, account=snapshot().model_copy(update=change))
    assert ctx.positions is None
    assert failed(i, ctx) >= {rules.RULE_AVERAGING_DOWN, rules.RULE_SAME_ACCOUNT_HEDGING}


@pytest.mark.parametrize("seconds", [5, -2])
def test_a_reading_at_the_limit_is_kept(seconds: int) -> None:
    i = intent()
    at = NOW - timedelta(seconds=seconds)
    assert build(i, account=snapshot(captured_at=at)).positions == ()
    assert build(i, spec=XAU.model_copy(update={"captured_at": NOW - timedelta(seconds=60)})).spec is not None


def test_the_positions_read_reach_the_rules() -> None:
    i = intent()
    losing = build(i, account=snapshot(positions=(position(),)))
    assert rules.RULE_AVERAGING_DOWN in failed(i, losing)
    opposite = build(i, account=snapshot(positions=(position(side=Side.SELL, profit=Decimal("3")),)))
    assert rules.RULE_SAME_ACCOUNT_HEDGING in failed(i, opposite)


# --- doublons et rejeu ----------------------------------------------------------------------------------------------


def test_the_intent_itself_is_not_its_own_replay() -> None:
    """L'intention est enregistrée avant d'être jugée : l'historique la contient toujours."""
    i = intent()
    assert failed(i, build(i, history=history(i))) == set()


def test_an_intent_already_commanded_is_a_replay() -> None:
    i = intent()
    ctx = build(i, history=history(i, commanded=frozenset({i.intent_id})))
    assert rules.RULE_DUPLICATE in failed(i, ctx)


def test_the_same_request_under_another_id_is_a_duplicate() -> None:
    i, twin = intent(), intent()
    assert rules.RULE_DUPLICATE in failed(i, build(i, history=history(twin, i)))


def test_a_history_that_misses_the_intent_is_older_than_it() -> None:
    i = intent()
    ctx = build(i, history=history(intent(symbol="EURUSD")))
    assert ctx.recent_intents is None
    assert rules.RULE_DUPLICATE in failed(i, ctx)


def test_a_history_shorter_than_the_duplicate_window_is_unknown() -> None:
    i = intent()
    ctx = build(i, history=history(i, since=NOW - WINDOW + timedelta(seconds=1)))
    assert ctx.recent_intents is None


# --- autres comptes -------------------------------------------------------------------------------------------------


def test_every_expected_account_must_be_read() -> None:
    i = intent()
    other = snapshot(account_ref=B, positions=(position(side=Side.SELL),))
    ctx = build(i, frozenset({B}), other_accounts=(other,))
    assert ctx.other_accounts == {B: other.positions}
    missing = build(i, frozenset({B, "xm-demo-c"}), other_accounts=(other,))
    assert missing.other_accounts is None


@pytest.mark.parametrize("change", [{"captured_at": NOW - timedelta(seconds=6)}, {"terminal_connected": False}])
def test_a_stale_other_account_makes_the_others_unknown(change: dict[str, Any]) -> None:
    i = intent()
    other = snapshot(account_ref=B).model_copy(update=change)
    assert build(i, frozenset({B}), other_accounts=(other,)).other_accounts is None


def test_two_snapshots_of_one_account_are_ambiguous() -> None:
    i = intent()
    pair = (snapshot(account_ref=B), snapshot(account_ref=B, positions=(position(side=Side.SELL),)))
    assert build(i, frozenset({B}), other_accounts=pair).other_accounts is None


def test_an_account_nobody_expected_is_kept_out() -> None:
    i = intent()
    assert build(i, other_accounts=(snapshot(account_ref=B),)).other_accounts == {}


def test_the_account_of_the_intent_is_not_another_account() -> None:
    i = intent()
    assert build(i, frozenset({A})).other_accounts == {}


# --- traçabilité et réglages ----------------------------------------------------------------------------------------


def test_each_dropped_piece_is_logged_by_code_without_a_login() -> None:
    i = intent()
    with capture_logs() as logs:
        build(i, spec=XAU.model_copy(update={"symbol": "EURUSD"}), account=snapshot(account_ref=B), tick=None)
    dropped = {(entry["piece"], entry["code"]) for entry in logs if entry["event"] == "compliance_piece_dropped"}
    assert dropped == {("spec", "FOREIGN"), ("account", "FOREIGN"), ("tick", "MISSING")}
    assert "12345678" not in str(logs)


@pytest.mark.parametrize(
    "over",
    [
        {"account_max_age_seconds": 0},
        {"account_max_age_seconds": 61},
        {"spec_max_age_seconds": 0},
        {"spec_max_age_seconds": 86_401},
        {"clock_skew_seconds": -1},
        {"clock_skew_seconds": 11},
    ],
)
def test_the_limits_are_bounded_and_have_no_default(over: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="hors bornes"):
        dataclasses.replace(LIMITS, **over)
    assert all(f.default is dataclasses.MISSING for f in dataclasses.fields(AssemblyLimits))


def test_every_reading_is_required() -> None:
    """Une pièce oubliée par l'appelant est une erreur de code, pas une valeur supposée."""
    for field in (*dataclasses.fields(ComplianceReadings), *dataclasses.fields(IntentHistory)):
        assert field.default is dataclasses.MISSING and field.default_factory is dataclasses.MISSING, field.name
