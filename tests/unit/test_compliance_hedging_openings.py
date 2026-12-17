"""Couverture dans un même compte (ADR 0040, invariant 1) : la règle voit aussi les ordres en attente et les entrées
signées sans issue réconciliée, pas seulement les positions. Une lecture absente, périmée ou incohérente refuse
(invariant 3)."""

from __future__ import annotations

import dataclasses
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.control_service_support import GOLD, SILVER, World, resting
from tests.factories import NOW, intent
from tests.factories import account as snapshot
from tests.unit.test_compliance_assemble import LIMITS, build, failed
from tests.unit.test_compliance_engine import context, engine
from tests.unit.test_compliance_rules import position
from tests.unit.test_control_service_judge import N, decided, failed_rules, refused
from traderia.control.compliance import rules
from traderia.control.compliance.assemble import RestingReading
from traderia.control.compliance.rules import RestingOpening
from traderia.control.risk.assemble import UnsettledEntries
from traderia.control.risk.engine import RiskInputCode
from traderia.control_service.unsettled import SignedEntry
from traderia.core.contracts import CheckResult, ComplianceStatus, PositionState, Side, TradeIntent

pytestmark = pytest.mark.unit

RULE = rules.RULE_SAME_ACCOUNT_HEDGING
COMMAND = UUID("01890000-0000-7000-8000-0000000000c1")
BUY_GOLD = RestingOpening(symbol="XAUUSD", side=Side.BUY)
SELL_GOLD = RestingOpening(symbol="XAUUSD", side=Side.SELL)
SELL_EURUSD = RestingOpening(symbol="EURUSD", side=Side.SELL)


def check(
    i: TradeIntent,
    *,
    positions: tuple[PositionState, ...] | None = (),
    resting_orders: tuple[RestingOpening, ...] | None = (),
    unsettled_entries: tuple[UUID, ...] | None = (),
) -> CheckResult:
    return rules.check_same_account_hedging(
        intent=i,
        positions=positions,
        resting_orders=resting_orders,
        unsettled_entries=unsettled_entries,
        settings=rules.ComplianceSettings(),
    )


def resting_reading(*orders: RestingOpening, **over: Any) -> RestingReading:
    return dataclasses.replace(RestingReading(orders=orders, listed_at=NOW), **over)


def unsettled(*commands: UUID, **over: Any) -> UnsettledEntries:
    return dataclasses.replace(UnsettledEntries(command_ids=commands, as_of=NOW, read_at=NOW), **over)


# --- la règle -------------------------------------------------------------------------------------------------------


def test_an_opposite_resting_order_on_the_same_symbol_is_refused() -> None:
    result = check(intent(), resting_orders=(SELL_GOLD,))
    assert (result.rule_id, result.passed) == (RULE, False)
    assert "ordre en attente opposé" in result.detail


@pytest.mark.parametrize("orders", [(), (BUY_GOLD,), (SELL_EURUSD,), (BUY_GOLD, SELL_EURUSD)])
def test_a_resting_order_of_the_same_side_or_another_symbol_is_left_to_other_rules(
    orders: tuple[RestingOpening, ...],
) -> None:
    assert check(intent(), resting_orders=orders).passed


def test_an_opposite_resting_order_is_found_among_others() -> None:
    assert not check(intent(), resting_orders=(BUY_GOLD, SELL_EURUSD, SELL_GOLD)).passed


def test_a_sell_intent_is_refused_by_a_resting_buy() -> None:
    sell = intent(side=Side.SELL, stop_loss=Decimal("4590.00"), take_profit=Decimal("4530.10"))
    assert not check(sell, resting_orders=(BUY_GOLD,)).passed
    assert check(sell, resting_orders=(SELL_GOLD,)).passed


def test_an_entry_without_a_settled_outcome_is_refused_because_its_side_is_unknown_to_the_rule() -> None:
    """``UNKNOWN`` compris : la commande a pu ouvrir une position opposée encore invisible (invariant 1), et la règle ne
    connaît ni son symbole ni son sens (invariant 3)."""
    result = check(intent(), unsettled_entries=(COMMAND,))
    assert (result.rule_id, result.passed) == (RULE, False)
    assert "sans issue" in result.detail
    assert check(intent(), unsettled_entries=()).passed


@pytest.mark.parametrize(
    ("over", "what"),
    [
        ({"positions": None}, "positions"),
        ({"resting_orders": None}, "ordres en attente"),
        ({"unsettled_entries": None}, "sans issue"),
    ],
)
def test_an_unknown_reading_refuses_the_opening(over: dict[str, Any], what: str) -> None:
    result = check(intent(), **over)
    assert (result.rule_id, result.passed) == (RULE, False)
    assert what in result.detail and "indisponible" in result.detail


def test_an_opposite_position_is_still_refused_whatever_the_other_readings() -> None:
    opposite = (position(side=Side.SELL, profit=Decimal("4")),)
    result = check(intent(), positions=opposite, resting_orders=(BUY_GOLD,))
    assert not result.passed
    assert "position opposée" in result.detail


def test_no_detail_says_provisional() -> None:
    for result in (
        check(intent(), resting_orders=(SELL_GOLD,)),
        check(intent(), unsettled_entries=(COMMAND,)),
        check(intent(), resting_orders=None),
    ):
        assert "provisoire" not in result.detail


# --- le moteur ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "over",
    [
        {"resting_orders": (SELL_GOLD,)},
        {"unsettled_entries": (COMMAND,)},
        {"resting_orders": None},
        {"unsettled_entries": None},
    ],
)
def test_the_engine_passes_both_readings_to_the_rule(over: dict[str, Any]) -> None:
    i = intent()
    decision = engine().evaluate(i, context(i, **over))
    assert decision.status is ComplianceStatus.REJECTED
    assert {c.rule_id for c in decision.checks if not c.passed} == {RULE}


def test_the_engine_lets_a_same_side_resting_order_through() -> None:
    i = intent()
    assert engine().evaluate(i, context(i, resting_orders=(BUY_GOLD,))).status is ComplianceStatus.ALLOWED


# --- l'assemblage ---------------------------------------------------------------------------------------------------


def test_complete_readings_reach_the_context() -> None:
    i = intent()
    ctx = build(i, resting=resting_reading(BUY_GOLD), unsettled=unsettled())
    assert (ctx.resting_orders, ctx.unsettled_entries) == ((BUY_GOLD,), ())
    assert failed(i, ctx) == set()


def test_the_resting_orders_and_entries_read_reach_the_rule() -> None:
    i = intent()
    assert RULE in failed(i, build(i, resting=resting_reading(SELL_GOLD)))
    assert RULE in failed(i, build(i, unsettled=unsettled(COMMAND)))


RESTING_CHANGES: list[tuple[dict[str, Any], str]] = [
    ({"listed_at": NOW - timedelta(seconds=LIMITS.account_max_age_seconds + 1)}, "STALE"),
    ({"listed_at": NOW + timedelta(seconds=LIMITS.clock_skew_seconds + 1)}, "STALE"),
    ({"listed_at": NOW + timedelta(milliseconds=1)}, "AFTER_POSITIONS"),
]


@pytest.mark.parametrize(("change", "code"), RESTING_CHANGES)
def test_stale_resting_orders_or_orders_listed_after_the_positions_are_unknown(
    change: dict[str, Any], code: str
) -> None:
    """Les ordres en attente se lisent avant les positions, dans la même passe : sinon un ordre exécuté entre les deux
    lectures échapperait aux deux."""
    i = intent()
    with capture_logs() as logs:
        ctx = build(i, resting=resting_reading(**change))
    assert [(e["piece"], e["code"]) for e in logs if e["event"] == "compliance_piece_dropped"] == [("resting", code)]
    assert ctx.resting_orders is None
    assert failed(i, ctx) == {RULE}


UNSETTLED_CHANGES: list[tuple[dict[str, Any], str]] = [
    ({"as_of": NOW + timedelta(milliseconds=1), "read_at": NOW + timedelta(milliseconds=1)}, "AFTER_START"),
    ({"as_of": NOW, "read_at": NOW - timedelta(milliseconds=1)}, "READ_EARLY"),
    (
        {
            "as_of": NOW - timedelta(seconds=LIMITS.account_max_age_seconds + 2),
            "read_at": NOW - timedelta(seconds=LIMITS.account_max_age_seconds + 1),
        },
        "STALE",
    ),
]


@pytest.mark.parametrize(("change", "code"), UNSETTLED_CHANGES)
def test_entries_described_after_the_pass_started_read_early_or_stale_are_unknown(
    change: dict[str, Any], code: str
) -> None:
    i = intent()
    with capture_logs() as logs:
        ctx = build(i, resting=resting_reading(listed_at=NOW), unsettled=unsettled(**change))
    assert [(e["piece"], e["code"]) for e in logs if e["event"] == "compliance_piece_dropped"] == [("unsettled", code)]
    assert ctx.unsettled_entries is None
    assert failed(i, ctx) == {RULE}


@pytest.mark.parametrize(("piece", "over"), [("resting", {"resting": None}), ("unsettled", {"unsettled": None})])
def test_a_missing_reading_is_logged_and_refuses(piece: str, over: dict[str, Any]) -> None:
    i = intent()
    with capture_logs() as logs:
        ctx = build(i, **over)
    assert (piece, "MISSING") in {(e["piece"], e["code"]) for e in logs if e["event"] == "compliance_piece_dropped"}
    assert failed(i, ctx) == {RULE}


def test_resting_orders_are_judged_against_positions_read_after_them() -> None:
    i = intent()
    earlier = NOW - timedelta(seconds=1)
    ctx = build(i, account=snapshot(captured_at=NOW), resting=resting_reading(listed_at=earlier), unsettled=unsettled())
    assert ctx.resting_orders == ()


# --- le jugement complet --------------------------------------------------------------------------------------------


def test_the_judge_refuses_an_opening_against_an_opposite_resting_order() -> None:
    world = World(orders=(resting(side=Side.SELL, price=Decimal("4540"), stop_loss=Decimal("4560")),))
    result = decided(world)
    assert result.compliance.status is ComplianceStatus.REJECTED
    assert RULE in failed_rules(result)


def test_the_judge_lets_a_same_side_resting_order_or_another_symbol_through() -> None:
    for order in (resting(), resting(symbol=SILVER, side=Side.SELL, stop_loss=Decimal("4560"))):
        result = decided(World(orders=(order,)))
        assert RULE not in failed_rules(result), order


def test_the_judge_never_reaches_compliance_with_an_unsettled_entry() -> None:
    """Le Risk Engine arrête déjà toute entrée tant qu'une autre est sans issue (``ENTRY_UNSETTLED``) : la règle de
    couverture la refuse aussi, pour le cas où cet arrêt viendrait à manquer."""
    world = World(entries=[SignedEntry(command_id=COMMAND, settled_at=None)])
    refused(world, N.RISK_INPUT_UNKNOWN, RiskInputCode.ENTRY_UNSETTLED, symbol=GOLD)
