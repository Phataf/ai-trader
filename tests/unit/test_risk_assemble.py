"""Assemblage du contexte de risque (jalon 1.7), jugé par le vrai ``RiskEngine``. Aucune règle ni limite n'est changée.

Une pièce absente, périmée ou étrangère reste absente et sa règle refuse. Deux champs ne savent pas dire « inconnu », le
nombre de positions et le coût : inconnus, aucun contexte n'est construit."""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from structlog.testing import capture_logs

from tests.factories import NOW, intent, mandate
from tests.factories import account as snapshot
from tests.unit.test_compliance_rules import position
from tests.unit.test_risk_engine import FINGERPRINT, SPEC
from tests.unit.test_risk_rules import event, ledger, status, tick
from traderia.control.risk import rules
from traderia.control.risk.assemble import (
    CalendarReading,
    ExitsDue,
    ExposureReading,
    IntegrityReading,
    KillSwitchReading,
    LedgerReading,
    MandateReading,
    MarginReading,
    PendingOrder,
    RiskAssemblyLimits,
    RiskReadings,
    StrategyReading,
    SymbolMeasures,
    UnsettledEntries,
    risk_context,
)
from traderia.control.risk.engine import RiskContext, RiskEngine, RiskInputCode, RiskInputUnavailableError
from traderia.core.contracts import (
    DataOrigin,
    KillSwitchLevel,
    KillSwitchState,
    RiskDecisionStatus,
    ServerClockSample,
    Side,
    StrategyHorizon,
    TradeIntent,
)
from traderia.core.ids import order_comment, uuid7
from traderia.core.provenance import EnvironmentKind

pytestmark = pytest.mark.unit

A, B = "xm-demo-a", "xm-demo-b"
D = Decimal
LIMITS = RiskAssemblyLimits(
    account_max_age_seconds=5,
    spec_max_age_seconds=60,
    clock_skew_seconds=2,
    ledger_max_age_seconds=10,
    margin_max_age_seconds=30,
    server_clock_max_age_seconds=3600,
    measures_max_age_seconds=86_400,
)


def unsettled(*commands: UUID, **over: Any) -> UnsettledEntries:
    base = UnsettledEntries(command_ids=commands, as_of=NOW - timedelta(seconds=1), read_at=NOW)
    return dataclasses.replace(base, **over)


def due(*tickets: int, **over: Any) -> ExitsDue:
    base = ExitsDue(position_tickets=tickets, as_of=NOW - timedelta(seconds=1), read_at=NOW)
    return dataclasses.replace(base, **over)


def exposure(**over: Any) -> ExposureReading:
    """Passe commencée une seconde plus tôt ; entrées sans issue et sorties dues lues ensuite, à la date de ce début."""
    base = ExposureReading(
        account=snapshot(),
        pending_orders=(),
        listed_at=NOW - timedelta(seconds=1),
        unsettled=unsettled(),
        exits_due=due(),
    )
    return dataclasses.replace(base, **over)


def measures(**over: Any) -> SymbolMeasures:
    base = SymbolMeasures(
        account_ref=A,
        symbol="XAUUSD",
        data_origin=DataOrigin.SIMULATED,
        measured_at=NOW - timedelta(hours=1),
        cost_per_lot=D(0),
        spread_reference_points=D(20),
    )
    return dataclasses.replace(base, **over)


def margin(**over: Any) -> MarginReading:
    base = MarginReading(account_ref=A, symbol="XAUUSD", side=Side.BUY, per_lot=D(100), measured_at=NOW)
    return dataclasses.replace(base, **over)


def kill(level: KillSwitchLevel = KillSwitchLevel.NONE, **over: Any) -> KillSwitchReading:
    base = KillSwitchReading(
        account_ref=A, state=KillSwitchState(level=level, since=NOW - timedelta(days=1)), read_at=NOW
    )
    return dataclasses.replace(base, **over)


def clock(**over: Any) -> ServerClockSample:
    base: dict[str, Any] = dict(account_ref=A, measured_at_utc=NOW, server_time_raw=1, offset_seconds=7200)
    return ServerClockSample(**{**base, **over})


def strategy(**over: Any) -> StrategyReading:
    base = StrategyReading(
        strategy_id=status().strategy_id,
        version=status().version,
        status=status(),
        registered_horizon=StrategyHorizon.INTRADAY,
    )
    return dataclasses.replace(base, **over)


def readings(**over: Any) -> RiskReadings:
    base = RiskReadings(
        mandate=MandateReading(mandate=mandate(), sha256=FINGERPRINT),
        ledger=LedgerReading(state=ledger(), last_loss_at=None),
        spec=SPEC,
        tick=tick(),
        kill_switch=kill(),
        integrity=IntegrityReading(allows_new_risk=True, checked_at=NOW - timedelta(hours=1)),
        strategy=strategy(),
        calendar=CalendarReading(captured_at=NOW - timedelta(hours=1), events=(event(),)),
        exposure=exposure(),
        measures=measures(),
        margin=margin(),
        server_clock=clock(),
    )
    return dataclasses.replace(base, **over)


def build(i: TradeIntent | None = None, *, now: datetime = NOW, **over: Any) -> RiskContext:
    return risk_context(i or intent(), readings(**over), now=now, environment=EnvironmentKind.SIMULATION, limits=LIMITS)


def failed(ctx: RiskContext, i: TradeIntent | None = None) -> set[str]:
    decision = RiskEngine().evaluate(i or intent(), ctx)
    assert (decision.status is RiskDecisionStatus.REJECTED) == any(not c.passed for c in decision.checks)
    return {c.rule_id for c in decision.checks if not c.passed}


def test_complete_readings_let_a_compliant_intent_through() -> None:
    ctx = build()
    assert failed(ctx) == set()
    assert (ctx.open_positions, ctx.cost_per_lot, ctx.mandate_sha256) == (0, D(0), FINGERPRINT)


def test_the_context_never_claims_a_verified_certificate() -> None:
    """Rien ne vérifie encore un certificat : le risque offensif reste refusé (ADR 0009)."""
    assert build().certificate_verified is False


# --- pièces absentes -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("piece", "rule"),
    [
        ("mandate", rules.RULE_MANDATE_IN_FORCE),
        ("spec", rules.RULE_SYMBOL),
        ("tick", rules.RULE_PRICE),
        ("kill_switch", rules.RULE_KILL_SWITCH),
        ("integrity", rules.RULE_INTEGRITY),
        ("strategy", rules.RULE_STATUS),
        ("strategy", rules.RULE_HORIZON),
        ("calendar", rules.RULE_CALENDAR),
    ],
)
def test_an_absent_piece_stays_absent_and_its_rule_refuses(piece: str, rule: str) -> None:
    absent: dict[str, Any] = {piece: None}
    assert rule in failed(build(**absent))


def test_an_absent_margin_refuses_the_sizing() -> None:
    assert build(margin=None).margin_per_lot is None
    assert any(r.startswith("risk.sizing") for r in failed(build(margin=None)))


def test_an_absent_spread_reference_refuses() -> None:
    assert failed(build(measures=measures(spread_reference_points=None))) == {rules.RULE_SPREAD}


def test_an_absent_server_clock_leaves_the_offset_unknown() -> None:
    assert build(server_clock=None).server_offset_seconds is None
    assert build().server_offset_seconds == 7200


def test_without_a_ledger_no_decision_is_possible() -> None:
    ctx = build(ledger=None)
    assert ctx.ledger is None
    with pytest.raises(RiskInputUnavailableError):
        RiskEngine().evaluate(intent(), ctx)


def test_the_last_loss_travels_with_the_ledger() -> None:
    at = NOW - timedelta(minutes=5)
    assert build(ledger=LedgerReading(state=ledger(), last_loss_at=at)).last_loss_at == at


# --- pièces étrangères ou périmées : aucune règle ne le verrait -----------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"account_ref": B},
        {"symbol": "XAGUSD"},
        {"data_origin": DataOrigin.EXTERNAL_HISTORICAL},
        {"captured_at": NOW - timedelta(seconds=61)},
        {"captured_at": NOW + timedelta(seconds=3)},
    ],
)
def test_foreign_or_stale_symbol_terms_count_as_absent(change: dict[str, Any]) -> None:
    ctx = build(spec=SPEC.model_copy(update=change))
    assert ctx.spec is None and rules.RULE_SYMBOL in failed(ctx)


def test_a_price_of_another_account_counts_as_absent() -> None:
    ctx = build(tick=tick().model_copy(update={"account_ref": B}))
    assert ctx.tick is None and rules.RULE_PRICE in failed(ctx)


@pytest.mark.parametrize(
    "change", [{"account_ref": B}, {"read_at": NOW - timedelta(seconds=6)}, {"read_at": NOW + timedelta(seconds=3)}]
)
def test_a_foreign_or_old_kill_switch_state_counts_as_absent(change: dict[str, Any]) -> None:
    """``KillSwitchState`` ne dit ni de quel compte il parle, ni quand il a été lu."""
    ctx = build(kill_switch=kill(**change))
    assert ctx.kill_switch is None and rules.RULE_KILL_SWITCH in failed(ctx)


def test_an_unknown_kill_switch_state_stays_unknown() -> None:
    assert rules.RULE_KILL_SWITCH in failed(build(kill_switch=kill(state=None)))
    assert rules.RULE_KILL_SWITCH in failed(build(kill_switch=kill(KillSwitchLevel.PAUSE_ENTRIES)))


@pytest.mark.parametrize("change", [{"strategy_id": "other-strategy"}, {"version": "9.9.9"}])
def test_the_horizon_of_another_strategy_counts_as_absent(change: dict[str, Any]) -> None:
    ctx = build(strategy=strategy(**change))
    assert ctx.registered_horizon is None and rules.RULE_HORIZON in failed(ctx)


@pytest.mark.parametrize(
    "change",
    [
        {"account_ref": B},
        {"symbol": "XAGUSD"},
        {"side": Side.SELL},
        {"measured_at": NOW - timedelta(seconds=31)},
        {"measured_at": NOW + timedelta(seconds=3)},
    ],
)
def test_a_foreign_or_old_margin_counts_as_absent(change: dict[str, Any]) -> None:
    assert build(margin=margin(**change)).margin_per_lot is None


@pytest.mark.parametrize("change", [{"account_ref": B}, {"measured_at_utc": NOW - timedelta(seconds=3601)}])
def test_a_foreign_or_old_server_clock_counts_as_absent(change: dict[str, Any]) -> None:
    assert build(server_clock=clock(**change)).server_offset_seconds is None


def test_an_old_ledger_counts_as_absent() -> None:
    late = NOW + timedelta(seconds=11)
    i = intent(created_at=late, expires_at=late + timedelta(seconds=60))
    read = unsettled(as_of=late, read_at=late)
    fresh = exposure(
        account=snapshot(captured_at=late), listed_at=late, unsettled=read, exits_due=due(as_of=late, read_at=late)
    )
    assert build(i, now=late, exposure=fresh).ledger is None


def test_a_ledger_of_another_account_is_refused_by_the_engine() -> None:
    """Gardé tel quel : la règle de cohérence le refuse, et ce refus s'enregistre."""
    other = ledger().model_copy(update={"account_ref": B})
    assert "risk.ledger.consistency" in failed(build(ledger=LedgerReading(state=other, last_loss_at=None)))


def test_every_dropped_piece_is_logged_without_its_content() -> None:
    with capture_logs() as logs:
        build(spec=None, kill_switch=kill(account_ref=B), measures=measures(spread_reference_points=None))
    dropped = {(e["piece"], e["code"]) for e in logs if e["event"] == "risk_piece_dropped"}
    assert dropped == {("spec", "MISSING"), ("kill_switch", "FOREIGN"), ("spread_reference", "MISSING")}


# --- nombre de positions : inconnu n'est pas zéro ------------------------------------------------------------------


def unbuildable(code: str, **over: Any) -> None:
    with capture_logs() as logs, pytest.raises(RiskInputUnavailableError) as caught:
        build(**over)
    assert caught.value.code is RiskInputCode(code)
    assert [e["code"] for e in logs if e["event"] == "risk_context_refused"] == [code]


def test_unknown_positions_build_nothing() -> None:
    unbuildable("POSITIONS_MISSING", exposure=None)
    unbuildable("POSITIONS_FOREIGN", exposure=exposure(account=snapshot(account_ref=B)))
    unbuildable("POSITIONS_STALE", exposure=exposure(account=snapshot(captured_at=NOW - timedelta(seconds=6))))
    unbuildable("POSITIONS_BLOCKED", exposure=exposure(account=snapshot(terminal_connected=False)))


def test_lists_read_after_the_positions_or_too_old_build_nothing() -> None:
    """Un ordre exécuté entre les deux lectures ne serait ni dans les positions, ni dans la liste."""
    unbuildable("LISTS_AFTER_POSITIONS", exposure=exposure(listed_at=NOW + timedelta(milliseconds=1)))
    unbuildable("LISTS_STALE", exposure=exposure(listed_at=NOW - timedelta(seconds=6)))
    assert build(exposure=exposure(listed_at=NOW)).open_positions == 0


def test_positions_and_pending_orders_count_together() -> None:
    read = exposure(
        account=snapshot(positions=(position(position_ticket=1), position(position_ticket=2))),
        pending_orders=(PendingOrder(ticket=3, comment=""),),
    )
    ctx = build(exposure=read)
    assert ctx.open_positions == 3 and rules.RULE_MAX_POSITIONS in failed(ctx)


def test_a_signed_entry_without_an_outcome_blocks_every_other_entry() -> None:
    """Ni son risque ni sa marge ne sont visibles au courtier : on attend son issue, même si sa position est déjà là."""
    command = uuid7()
    unbuildable("ENTRY_UNSETTLED", exposure=exposure(unsettled=unsettled(command)))
    opened = snapshot(positions=(position(comment=order_comment(command)),))
    unbuildable("ENTRY_UNSETTLED", exposure=exposure(account=opened, unsettled=unsettled(command)))


def test_unsettled_entries_describe_the_start_of_the_pass_or_earlier() -> None:
    """Décrites à une date plus tardive, elles tairaient une entrée aboutie pendant la lecture du courtier."""
    start = NOW - timedelta(seconds=1)
    late = unsettled(as_of=start + timedelta(milliseconds=1))
    unbuildable("UNSETTLED_AFTER_START", exposure=exposure(unsettled=late))
    assert build(exposure=exposure(unsettled=unsettled(as_of=start))).open_positions == 0
    assert build(exposure=exposure(unsettled=unsettled(as_of=start - timedelta(minutes=5)))).open_positions == 0


def test_unsettled_entries_are_read_after_the_moment_they_describe() -> None:
    start = NOW - timedelta(seconds=1)
    early = unsettled(read_at=start - timedelta(milliseconds=1))
    unbuildable("UNSETTLED_READ_EARLY", exposure=exposure(unsettled=early))
    assert build(exposure=exposure(unsettled=unsettled(read_at=start))).open_positions == 0


def test_an_old_or_future_list_of_unsettled_entries_builds_nothing() -> None:
    old = unsettled(as_of=NOW - timedelta(seconds=9), read_at=NOW - timedelta(seconds=6))
    unbuildable("UNSETTLED_STALE", exposure=exposure(unsettled=old))
    unbuildable("UNSETTLED_STALE", exposure=exposure(unsettled=unsettled(read_at=NOW + timedelta(seconds=3))))


# --- sorties dues (173-Q3, décision du propriétaire du 2026-12-18 à 11:40) ----------------------------------------


def test_an_exit_still_due_blocks_every_new_entry_on_the_account() -> None:
    """« Aucune nouvelle entrée sur un compte lorsqu'une sortie reste due. » Une seule suffit, quel que soit son
    symbole ; la position peut encore être visible ou déjà partie entre deux lectures."""
    unbuildable("EXIT_DUE", exposure=exposure(exits_due=due(7)))
    held = snapshot(positions=(position(position_ticket=7),))
    unbuildable("EXIT_DUE", exposure=exposure(account=held, exits_due=due(7)))
    unbuildable("EXIT_DUE", exposure=exposure(exits_due=due(7, 8)))
    assert build(exposure=exposure(account=held)).open_positions == 1


def test_exits_due_describe_the_start_of_the_pass_or_earlier() -> None:
    """Décrites plus tard, elles tairaient une sortie finie pendant la lecture, dont la position serait encore là."""
    start = NOW - timedelta(seconds=1)
    unbuildable("EXITS_DUE_AFTER_START", exposure=exposure(exits_due=due(as_of=start + timedelta(milliseconds=1))))
    assert build(exposure=exposure(exits_due=due(as_of=start))).open_positions == 0
    assert build(exposure=exposure(exits_due=due(as_of=start - timedelta(minutes=5)))).open_positions == 0


def test_exits_due_are_read_after_the_moment_they_describe() -> None:
    start = NOW - timedelta(seconds=1)
    unbuildable("EXITS_DUE_READ_EARLY", exposure=exposure(exits_due=due(read_at=start - timedelta(milliseconds=1))))
    assert build(exposure=exposure(exits_due=due(read_at=start))).open_positions == 0


def test_an_old_or_future_list_of_exits_due_builds_nothing() -> None:
    old = due(as_of=NOW - timedelta(seconds=9), read_at=NOW - timedelta(seconds=6))
    unbuildable("EXITS_DUE_STALE", exposure=exposure(exits_due=old))
    unbuildable("EXITS_DUE_STALE", exposure=exposure(exits_due=due(read_at=NOW + timedelta(seconds=3))))


def test_an_unsettled_entry_is_named_before_an_exit_due() -> None:
    """Deux refus : le premier nommé reste celui qui existait déjà."""
    unbuildable("ENTRY_UNSETTLED", exposure=exposure(unsettled=unsettled(uuid7()), exits_due=due(7)))


def test_the_engine_names_why_it_cannot_decide() -> None:
    broke = ledger().model_copy(update={"capital_start": D(0)})
    for over, code in (
        ({"ledger": None}, RiskInputCode.LEDGER_MISSING),
        ({"ledger": LedgerReading(state=broke, last_loss_at=None)}, RiskInputCode.EQUITY_NOT_POSITIVE),
    ):
        changed: dict[str, Any] = over
        with pytest.raises(RiskInputUnavailableError) as caught:
            RiskEngine().evaluate(intent(), build(**changed))
        assert caught.value.code is code


def test_an_order_whose_position_exists_counts_once() -> None:
    tag = order_comment(uuid7())
    opened = snapshot(positions=(position(position_ticket=7, comment=tag),))
    by_comment = (PendingOrder(ticket=6, comment=tag),)
    assert build(exposure=exposure(account=opened, pending_orders=by_comment)).open_positions == 1
    by_ticket = (PendingOrder(ticket=7, comment=""),)  # en couverture, la position garde le ticket de son ordre
    assert build(exposure=exposure(account=opened, pending_orders=by_ticket)).open_positions == 1


def test_two_positions_with_the_same_comment_count_twice() -> None:
    tag = order_comment(uuid7())
    two = snapshot(positions=(position(position_ticket=1, comment=tag), position(position_ticket=2, comment=tag)))
    assert build(exposure=exposure(account=two)).open_positions == 2


def test_orders_without_a_system_comment_are_never_merged() -> None:
    by_hand = snapshot(positions=(position(position_ticket=1, comment=""),))
    pending = (PendingOrder(ticket=2, comment=""), PendingOrder(ticket=3, comment=""))
    assert build(exposure=exposure(account=by_hand, pending_orders=pending)).open_positions == 3


# --- coût : inconnu n'est pas gratuit ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "read",
    [
        None,
        measures(cost_per_lot=None),
        measures(cost_per_lot=D(-1)),
        measures(account_ref=B),
        measures(symbol="XAGUSD"),
        measures(data_origin=DataOrigin.EXTERNAL_HISTORICAL),
    ],
)
def test_an_unknown_cost_builds_nothing(read: SymbolMeasures | None) -> None:
    unbuildable("COST_UNKNOWN", measures=read)


@pytest.mark.parametrize("at", [NOW - timedelta(seconds=86_401), NOW + timedelta(seconds=3)])
def test_measures_too_old_or_from_the_future_build_nothing(at: datetime) -> None:
    unbuildable("MEASURES_STALE", measures=measures(measured_at=at))


def test_measures_at_the_age_limit_are_kept() -> None:
    assert build(measures=measures(measured_at=NOW - timedelta(days=1))).spread_reference_points == D(20)


def test_the_cost_reaches_the_sizing() -> None:
    free, costly = (
        RiskEngine().evaluate(intent(), build(measures=measures(cost_per_lot=D(c)))).volume_lots for c in (0, 20)
    )
    assert free is not None and costly is not None and costly < free


# --- réglages ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "change",
    [
        {"ledger_max_age_seconds": 0},
        {"ledger_max_age_seconds": 61},
        {"margin_max_age_seconds": 0},
        {"margin_max_age_seconds": 301},
        {"server_clock_max_age_seconds": 0},
        {"server_clock_max_age_seconds": 86_401},
        {"measures_max_age_seconds": 0},
        {"measures_max_age_seconds": 604_801},
        {"account_max_age_seconds": 61},
    ],
)
def test_the_ages_stay_within_bounds(change: dict[str, int]) -> None:
    with pytest.raises(ValueError, match="hors bornes"):
        dataclasses.replace(LIMITS, **change)
