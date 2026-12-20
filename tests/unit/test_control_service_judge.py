"""Le jugement d'une entrée (jalon 1.7) : un refus testé pour chaque fait manquant, le registre comme seule écriture.

Les moteurs, les assembleurs et le registre virtuel sont les vrais ; seules les lectures sont fictives."""

from __future__ import annotations

import dataclasses
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any

import pytest
from structlog.testing import capture_logs

from tests.control_service_support import (
    GOLD,
    SILVER,
    A,
    B,
    C,
    D,
    MemoryRegister,
    World,
    deal,
    entry_intent,
    judge_of,
    measures,
    opening,
    resting,
    signed,
    weekly,
)
from tests.factories import NOW
from tests.unit.test_compliance_rules import position
from tests.unit.test_risk_engine import SPEC
from tests.unit.test_risk_rules import tick
from traderia.control.compliance import rules as compliance_rules
from traderia.control.risk import rules as risk_rules
from traderia.control.risk.assemble import RiskReadings, risk_context
from traderia.control.risk.engine import RiskContext, RiskInputCode
from traderia.control_service.outcomes import Judged, NotJudged, NotJudgedCode, ReadPiece
from traderia.control_service.unsettled import SignedEntry, unsettled_entries
from traderia.core.contracts import (
    ComplianceStatus,
    DataOrigin,
    DealRecord,
    LedgerEntryKind,
    LossBudget,
    ProfitTargets,
    RiskDecisionStatus,
    Side,
    TradeIntent,
)
from traderia.core.contracts.enums import CycleKind, DealEntry, DealKind, DealReason, ExecutionOrigin, ProfitOption
from traderia.core.ids import uuid7
from traderia.cycles.deals import DealCode
from traderia.cycles.exposure import ExposureCode

pytestmark = pytest.mark.unit

N = NotJudgedCode
K = LedgerEntryKind


def decided(world: World, **over: Any) -> Judged:
    result = judge_of(world).judge(entry_intent(world, **over))
    assert isinstance(result, Judged), result
    return result


def refused(world: World, code: NotJudgedCode, cause: StrEnum | None = None, **over: Any) -> None:
    result = judge_of(world).judge(entry_intent(world, **over))
    assert isinstance(result, NotJudged), result
    assert (result.code, result.cause) == (code, cause)


def names(world: World) -> list[str]:
    return [name for name, _ in world.calls]


def untouched(world: World) -> bool:
    return len(world.store.entries) == 1 and not world.store.states and "record" not in names(world)


def failed_rules(result: Judged) -> set[str]:
    return {c.rule_id for d in (result.risk, result.compliance) for c in d.checks if not c.passed}


def kinds(world: World) -> list[LedgerEntryKind]:
    return [e.kind for e in world.store.entries]


# --- un jugement complet --------------------------------------------------------------------------------------------


def test_complete_readings_give_both_decisions_and_only_the_register_is_written() -> None:
    world = World()
    result = decided(world)
    assert (result.risk.status, result.compliance.status) == (RiskDecisionStatus.APPROVED, ComplianceStatus.ALLOWED)
    assert result.account_ref == A and len(world.store.entries) == 1 and list(world.store.states) == [NOW]
    assert names(world) == [
        "broker_facts",
        "unsettled_entries",
        "exits_due",
        "control_facts",
        "verified_status",
        "registered_horizon",
        "register",
        "record",
    ]


def test_the_compliance_engine_judges_even_after_a_risk_rejection() -> None:
    result = decided(World(over={"integrity": None}))
    assert result.risk.status is RiskDecisionStatus.REJECTED
    assert {risk_rules.RULE_INTEGRITY, compliance_rules.RULE_RISK_DECISION} <= failed_rules(result)
    assert len(result.compliance.checks) > 1


def test_the_other_accounts_come_from_the_configuration() -> None:
    world = World()
    decided(world)
    assert world.calls[0] == ("broker_facts", frozenset({B}))


def test_the_account_of_the_intent_must_be_expected() -> None:
    for ref in (C, "xm-demo-z"):  # modèle non rempli, compte inconnu
        world = World()
        refused(world, N.ACCOUNT_UNEXPECTED, account_ref=ref)
        assert world.calls == []


# --- un fait manquant : jamais « rien » -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("missing", "code", "cause"),
    [
        ("resting", N.READ_FAILED, ReadPiece.RESTING_ORDERS),
        ("account", N.READ_FAILED, ReadPiece.ACCOUNT),
        ("deals", N.READ_FAILED, ReadPiece.DEALS),
        ("unsettled", N.READ_FAILED, ReadPiece.UNSETTLED_ENTRIES),
        ("command_owners", N.READ_FAILED, ReadPiece.COMMAND_OWNERS),
        ("mandate", N.MANDATE_MISSING, None),
    ],
)
def test_a_missing_fact_judges_nothing_and_writes_nothing(
    missing: str, code: NotJudgedCode, cause: StrEnum | None
) -> None:
    world = World(over={missing: None})
    refused(world, code, cause)
    assert untouched(world)


@pytest.mark.parametrize(
    ("name", "cause"),
    [
        ("broker_facts", ReadPiece.BROKER),
        ("unsettled_entries", ReadPiece.UNSETTLED_ENTRIES),
        ("control_facts", ReadPiece.CONTROL),
        ("register", ReadPiece.REGISTER),
    ],
)
def test_a_reading_that_raises_is_a_missing_fact_and_its_text_is_not_logged(name: str, cause: ReadPiece) -> None:
    world = World(broken={name})
    with capture_logs() as logs:
        refused(world, N.READ_FAILED, cause)
    assert untouched(world)
    failures = [e for e in logs if e["event"] == "control_reading_failed"]
    assert [(e["piece"], e["error_type"]) for e in failures] == [(cause.value, "RuntimeError")]
    assert "12345678" not in repr(logs)


@pytest.mark.parametrize(
    ("over", "rule"),
    [
        ({"symbols": None}, risk_rules.RULE_SYMBOL),
        ({"symbols": None}, risk_rules.RULE_PRICE),
        ({"symbols": {}}, risk_rules.RULE_SYMBOL),
        ({"kill_switch": None}, risk_rules.RULE_KILL_SWITCH),
        ({"integrity": None}, risk_rules.RULE_INTEGRITY),
        ({"calendar": None}, risk_rules.RULE_CALENDAR),
        ({"history": None}, compliance_rules.RULE_DUPLICATE),
    ],
)
def test_a_missing_fact_that_a_rule_can_name_is_refused_by_that_rule(over: dict[str, Any], rule: str) -> None:
    assert rule in failed_rules(decided(World(over=over)))


@pytest.mark.parametrize("read", [None, ()])
def test_an_unread_other_account_only_warns_in_demo(read: Any) -> None:
    """Politique de ``config/compliance.yaml`` (clause 67.4) : avertissement en démo, refus en réel. Le service ne la
    durcit ni ne l'assouplit ; l'avertissement reste dans la décision."""
    result = decided(World(over={"other_accounts": read}))
    assert result.compliance.status is ComplianceStatus.ALLOWED
    check = next(c for c in result.compliance.checks if c.rule_id == compliance_rules.RULE_INTER_ACCOUNT)
    assert check.passed and "inconnues" in check.detail


@pytest.mark.parametrize(
    ("piece", "rule"),
    [
        ("spec", risk_rules.RULE_SYMBOL),
        ("tick", risk_rules.RULE_PRICE),
        ("margins", "risk.sizing.margin_unknown"),
    ],
)
def test_a_missing_symbol_piece_is_refused_by_its_rule(piece: str, rule: str) -> None:
    world = World()
    missing: dict[str, Any] = {piece: None}
    world.over["symbols"] = {GOLD: world.symbol_facts(GOLD, **missing)}
    assert rule in failed_rules(decided(world))


def test_the_margin_of_the_judged_side_is_the_one_used() -> None:
    world = World()
    margins = world.symbol_facts(GOLD).margins
    assert margins is not None
    world.over["symbols"] = {GOLD: world.symbol_facts(GOLD, margins={Side.SELL: margins[Side.SELL]})}
    assert "risk.sizing.margin_unknown" in failed_rules(decided(world))


@pytest.mark.parametrize(
    ("name", "rule"),
    [("verified_status", risk_rules.RULE_STATUS), ("registered_horizon", risk_rules.RULE_HORIZON)],
)
def test_an_unreadable_status_or_horizon_is_refused_by_its_rule(name: str, rule: str) -> None:
    assert rule in failed_rules(decided(World(broken={name})))


def test_an_unknown_horizon_is_refused() -> None:
    assert risk_rules.RULE_HORIZON in failed_rules(decided(World(horizon=None)))


@pytest.mark.parametrize("read", [None, {}, {SILVER: measures(SILVER)}])
def test_unknown_costs_judge_nothing(read: Any) -> None:
    refused(World(over={"measures": read}), N.RISK_INPUT_UNKNOWN, RiskInputCode.COST_UNKNOWN)


@pytest.mark.parametrize(
    ("change", "cause"),
    [
        ({"account_ref": B}, RiskInputCode.POSITIONS_FOREIGN),
        ({"captured_at": NOW - timedelta(seconds=16)}, RiskInputCode.POSITIONS_STALE),
        ({"terminal_connected": False}, RiskInputCode.POSITIONS_BLOCKED),
    ],
)
def test_an_unusable_account_judges_nothing_and_writes_nothing(change: dict[str, Any], cause: RiskInputCode) -> None:
    world = World(account=change)
    refused(world, N.RISK_INPUT_UNKNOWN, cause)
    assert untouched(world)


def test_an_unforeseen_error_is_not_a_decision_and_its_text_is_not_logged(monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: Any, **__: Any) -> None:
        raise KeyError("compte 12345678")

    monkeypatch.setattr("traderia.control_service.judge.compliance_context", broken)
    with capture_logs() as logs:
        refused(World(), N.SERVICE_ERROR)
    assert [e["error_type"] for e in logs if e["event"] == "entry_judgement_error"] == ["KeyError"]
    assert "12345678" not in repr(logs)


def test_failures_to_judge_never_count_as_refusals() -> None:
    world = World(over={"deals": None})
    judge = judge_of(world)
    judge.judge(entry_intent(world))
    world.over = {"integrity": None}
    judge.judge(entry_intent(world))
    assert judge.log.judged == 1
    assert judge.log.not_judged == {(N.READ_FAILED, ReadPiece.DEALS): 1}


# --- le registre : chaque écriture une fois -------------------------------------------------------------------------


def started_world() -> World:
    """Un premier jugement, puis une position ouverte, pas encore vue par le registre."""
    world = World()
    decided(world)
    world.open()
    world.clock.advance(5)
    return world


def test_the_open_position_reaches_the_ledger_once() -> None:
    world = started_world()
    decided(world)
    world.clock.advance(5)
    decided(world)
    assert kinds(world) == [K.OPENING_CAPITAL, K.COMMISSION]
    state = world.store.reading().last_state
    assert state is not None and len(world.store.states) == 3
    assert (state.equity, state.unrealized_pnl, state.trades_today) == (D("97.90"), D("-2.00"), 1)
    assert state.open_risk == D("0.4")  # 0,02 lot, 20 de distance, 1 USD par lot et par unité


def test_two_judgements_on_the_same_reading_write_one_state() -> None:
    """Une lecture publiée peut servir deux fois ; un état a son instant pour clé."""
    world = World()
    decided(world)
    world.account["captured_at"] = NOW
    world.clock.advance(1)
    world.over["measures"] = {GOLD: measures(GOLD, cost_per_lot=D(7))}
    world.orders = (resting(),)  # risque ouvert différent, même instant
    decided(world)
    assert list(world.store.states) == [NOW] and names(world).count("record") == 1


def test_a_reading_older_than_the_last_state_judges_nothing() -> None:
    world = World()
    decided(world)
    world.account["captured_at"] = NOW - timedelta(seconds=1)
    world.clock.advance(1)
    refused(world, N.READING_OUTDATED)
    assert list(world.store.states) == [NOW]


def test_a_judgement_that_fails_after_the_register_was_extended_loses_and_repeats_nothing() -> None:
    world = started_world()
    world.account["positions"] = ()
    world.deals = (*world.deals, deal(None, profit=D("-3"), at=NOW - timedelta(minutes=30)))
    world.over = {"measures": {GOLD: measures(GOLD, measured_at=NOW - timedelta(days=2))}}
    refused(world, N.RISK_INPUT_UNKNOWN, RiskInputCode.MEASURES_STALE)
    written = list(world.store.entries)
    assert kinds(world) == [K.OPENING_CAPITAL, K.COMMISSION, K.REALIZED_PNL]
    world.over = {}
    world.clock.advance(5)
    decided(world)
    assert world.store.entries == written


def test_a_write_whose_answer_is_lost_is_not_judged_then_not_repeated() -> None:
    world = started_world()
    world.store.fail = "after"
    refused(world, N.REGISTER_WRITE_FAILED)
    world.store.fail = ""
    world.clock.advance(5)
    decided(world)
    assert kinds(world) == [K.OPENING_CAPITAL, K.COMMISSION]


def test_a_write_that_failed_is_done_by_the_next_judgement() -> None:
    world = started_world()
    world.store.fail = "before"
    with capture_logs() as logs:
        refused(world, N.REGISTER_WRITE_FAILED)
    assert kinds(world) == [K.OPENING_CAPITAL] and "12345678" not in repr(logs)
    world.store.fail = ""
    decided(world)
    assert kinds(world) == [K.OPENING_CAPITAL, K.COMMISSION]


def test_another_writer_wins_and_nothing_is_judged() -> None:
    """Deux services sur le même registre : le second perd, sans rien écrire."""
    world = started_world()
    outdated = world.store.reading()
    decided(world)
    written = list(world.store.entries)
    world.clock.advance(5)
    world.stale_register = outdated
    refused(world, N.REGISTER_CONFLICT)
    assert world.store.entries == written


def test_writing_the_same_thing_twice_changes_nothing() -> None:
    world = started_world()
    decided(world)
    before = world.store.reading()
    assert before.last_state is not None
    world.store.record(before.entries[1:], before.last_state, after=None)
    assert world.store.reading() == before


# --- transactions et positions d'instants différents ----------------------------------------------------------------


def held_world() -> World:
    """Une position ouverte, déjà inscrite au registre."""
    world = started_world()
    decided(world)
    world.clock.advance(5)
    return world


def test_a_close_seen_before_its_deal_is_refused_then_clears_by_itself() -> None:
    world = held_world()
    before = world.store.reading()
    world.account["positions"] = ()
    refused(world, N.DEALS_REFUSED, DealCode.HISTORY_INCOMPLETE)
    assert world.store.reading() == before
    world.deals = (*world.deals, deal(None, profit=D("-2"), at=world.clock.now()))
    world.clock.advance(5)
    decided(world)
    world.clock.advance(5)
    decided(world)
    assert kinds(world) == [K.OPENING_CAPITAL, K.COMMISSION, K.REALIZED_PNL]


def test_a_close_between_positions_and_deals_is_refused_then_clears_by_itself() -> None:
    world = held_world()
    before, at = world.store.reading(), world.clock.now()
    held = world.deals
    world.deals = (*held, deal(None, profit=D("-2"), at=at + timedelta(milliseconds=200)))
    refused(world, N.DEALS_REFUSED, DealCode.FUTURE)
    world.deals = (*held, deal(None, profit=D("-2"), at=at))  # même instant que les positions
    refused(world, N.DEALS_REFUSED, DealCode.HISTORY_INCOMPLETE)
    assert world.store.reading() == before
    world.account["positions"] = ()
    world.clock.advance(5)
    decided(world)
    assert kinds(world) == [K.OPENING_CAPITAL, K.COMMISSION, K.REALIZED_PNL]


def test_a_position_nobody_signed_judges_nothing() -> None:
    world = World(over={"command_owners": {}})
    world.open()
    refused(world, N.DEALS_REFUSED, DealCode.UNATTRIBUTED)
    assert untouched(world)


# --- entrées sans issue ---------------------------------------------------------------------------------------------


def test_an_entry_settled_exactly_at_the_start_of_the_reading_is_unsettled() -> None:
    ids = [uuid7() for _ in range(4)]
    settled = [NOW - timedelta(microseconds=1), NOW, NOW + timedelta(seconds=1), None]
    entries = [SignedEntry(command_id=c, settled_at=at) for c, at in zip(ids, settled, strict=True)]
    read = unsettled_entries(entries, as_of=NOW, read_at=NOW + timedelta(seconds=2))
    assert read.command_ids == tuple(ids[1:])
    assert (read.as_of, read.read_at) == (NOW, NOW + timedelta(seconds=2))


def test_an_entry_that_settles_during_the_reading_blocks_the_judgement() -> None:
    """Son résultat est connu quand on le demande, mais sa position n'était pas encore visible."""
    world = World(slow={"broker_facts": 2})
    world.entries = [SignedEntry(command_id=uuid7(), settled_at=NOW + timedelta(seconds=1))]
    refused(world, N.RISK_INPUT_UNKNOWN, RiskInputCode.ENTRY_UNSETTLED)
    assert ("unsettled_entries", NOW) in world.calls  # le début de la passe, pas sa fin
    world.slow = {}
    world.clock.advance(5)
    decided(world)


# --- âges : chaque lecture a le sien --------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["control_facts", "register", "record"])
def test_a_slow_step_makes_an_earlier_reading_stale(name: str) -> None:
    refused(World(slow={name: 16}), N.RISK_INPUT_UNKNOWN, RiskInputCode.POSITIONS_STALE)


@pytest.mark.parametrize("name", ["control_facts", "record"])
def test_a_slow_step_makes_the_price_stale_before_the_positions(name: str) -> None:
    result = decided(World(slow={name: 6}))
    assert risk_rules.RULE_PRICE in failed_rules(result)
    assert result.risk.decided_at == NOW + timedelta(seconds=6)


# --- ordres en attente ----------------------------------------------------------------------------------------------


def test_a_resting_order_counts_with_its_risk_and_its_margin() -> None:
    world = World(orders=(resting(),), account={"margin": D("3")})
    decided(world)
    state = world.store.reading().last_state
    assert state is not None and (state.open_risk, state.margin_used) == (D("0.4"), D("5"))


def test_resting_orders_count_as_positions() -> None:
    world = World(orders=(resting(), resting(ticket=701)))
    assert risk_rules.RULE_MAX_POSITIONS in failed_rules(decided(world))


def test_a_resting_order_without_a_stop_judges_nothing() -> None:
    refused(World(orders=(resting(stop_loss=None),)), N.EXPOSURE_UNKNOWN, ExposureCode.NO_STOP)


@pytest.mark.parametrize(
    "change",
    [
        None,
        {"account_ref": B},
        {"symbol": SILVER},
        {"side": Side.SELL},
        {"per_lot": D(0)},
        {"measured_at": NOW - timedelta(seconds=31)},
    ],
)
def test_a_resting_order_without_a_usable_margin_judges_nothing(change: dict[str, Any] | None) -> None:
    world = World(orders=(resting(),))
    facts = world.symbol_facts(GOLD)
    assert facts.margins is not None
    margins = {} if change is None else {Side.BUY: dataclasses.replace(facts.margins[Side.BUY], **change)}
    world.over["symbols"] = {GOLD: dataclasses.replace(facts, margins=margins)}
    refused(world, N.EXPOSURE_UNKNOWN, ReadPiece.RESTING_MARGIN)
    assert untouched(world)


def test_the_symbols_of_positions_and_orders_are_asked_for() -> None:
    world = World(orders=(resting(symbol=SILVER),))
    decided(world)
    assert ("control_facts", frozenset({GOLD, SILVER})) in world.calls


# --- position sur un autre symbole ----------------------------------------------------------------------------------


def silver_world() -> World:
    world = World()
    decided(world)
    world.open(symbol=SILVER)
    return world


def test_a_position_on_another_symbol_is_valued_with_its_own_terms() -> None:
    world = silver_world()
    world.clock.advance(5)
    decided(world)
    assert ("control_facts", frozenset({GOLD, SILVER})) in world.calls
    state = world.store.reading().last_state
    assert state is not None and state.open_risk == D("0.4")


FOREIGN_TICK = tick(symbol=SILVER, account_ref=B)
FOREIGN_SPEC = SPEC.model_copy(update={"symbol": SILVER, "data_origin": DataOrigin.EXTERNAL_HISTORICAL})


@pytest.mark.parametrize(
    ("change", "cause"),
    [
        ({"spec": None}, ExposureCode.NO_TERMS),
        ({"spec": FOREIGN_SPEC}, ExposureCode.NO_TERMS),
        ({"tick": None}, ReadPiece.POSITION_PRICE),
        ({"tick": FOREIGN_TICK}, ReadPiece.POSITION_PRICE),
        ({"tick": tick()}, ReadPiece.POSITION_PRICE),
    ],
)
def test_missing_terms_of_another_position_judge_nothing(change: dict[str, Any], cause: StrEnum) -> None:
    world = silver_world()
    world.over["symbols"] = {GOLD: world.symbol_facts(GOLD), SILVER: world.symbol_facts(SILVER, **change)}
    refused(world, N.EXPOSURE_UNKNOWN, cause)
    assert kinds(world) == [K.OPENING_CAPITAL]


def test_old_terms_of_another_position_judge_nothing() -> None:
    world = silver_world()
    facts = world.symbol_facts(SILVER)
    assert facts.spec is not None
    old = facts.spec.model_copy(update={"captured_at": NOW - timedelta(seconds=61)})
    world.over["symbols"] = {GOLD: world.symbol_facts(GOLD), SILVER: dataclasses.replace(facts, spec=old)}
    refused(world, N.EXPOSURE_UNKNOWN, ExposureCode.NO_TERMS)


@pytest.mark.parametrize("change", [{"measured_at": NOW - timedelta(days=2)}, {"account_ref": B}, {"symbol": GOLD}])
def test_unusable_costs_of_another_position_judge_nothing(change: dict[str, Any]) -> None:
    world = silver_world()
    world.over["measures"] = {GOLD: measures(GOLD), SILVER: dataclasses.replace(measures(SILVER), **change)}
    refused(world, N.EXPOSURE_UNKNOWN, ExposureCode.NO_COST)


# --- ce que seul le dernier état porte ------------------------------------------------------------------------------


def test_a_loss_budget_reached_by_an_unrealized_loss_stays_locked() -> None:
    world = World(mandate=signed(loss_budget=LossBudget(total_usd=D("20"))))
    decided(world)
    world.open(profit=D("-25"))
    world.clock.advance(5)
    assert risk_rules.RULE_LOSS_BUDGET in failed_rules(decided(world))
    world.account["positions"] = (position(profit=D("5")),)
    world.clock.advance(5)
    assert risk_rules.RULE_LOSS_BUDGET in failed_rules(decided(world))
    state = world.store.reading().last_state
    assert state is not None and state.loss_budget_exhausted_at == NOW + timedelta(seconds=5)


def test_what_closed_cycles_and_targets_left_is_kept() -> None:
    world = World()
    decided(world)
    left: dict[str, Any] = {"unrealized_carried_in": D("3"), "targets_reached_pct": (D(25),)}
    world.store.states[NOW] = world.store.states[NOW].model_copy(update=left)
    world.clock.advance(5)
    decided(world)
    state = world.store.reading().last_state
    assert state is not None and state.as_of > NOW
    assert (state.unrealized_carried_in, state.targets_reached_pct) == (D("3"), (D(25),))


def test_the_highest_point_is_kept() -> None:
    world = World()
    decided(world)
    world.open(profit=D("30"))
    world.clock.advance(5)
    decided(world)
    world.account["positions"] = (position(profit=D("1")),)
    world.clock.advance(5)
    decided(world)
    state = world.store.reading().last_state
    assert state is not None and state.peak_performance_equity == D("129.90")


def test_a_lost_state_is_never_replaced_by_a_new_one() -> None:
    world = held_world()
    world.store.states.clear()
    refused(world, N.LEDGER_STATE_LOST)


def cash(at: datetime) -> DealRecord:
    flow: dict[str, Any] = {"kind": DealKind.BALANCE, "kind_raw": 2, "entry": DealEntry.NONE, "position_ticket": None}
    manual = {"origin": ExecutionOrigin.MANUAL, "reason": DealReason.CLIENT, "reason_raw": 0}
    nothing = {"symbol": None, "side": None, "volume_lots": D(0), "price": D(0)}
    return deal(None, **flow, **manual, **nothing, profit=D("10"), at=at)


def test_a_lost_state_is_noticed_after_a_deposit_alone() -> None:
    world = World(deals=(cash(NOW - timedelta(hours=1)),))
    decided(world)
    assert kinds(world) == [K.OPENING_CAPITAL, K.MANUAL_DEPOSIT]
    world.store.states.clear()
    world.clock.advance(5)
    refused(world, N.LEDGER_STATE_LOST)


def test_a_deal_found_late_for_the_same_reading_waits_for_the_next_one() -> None:
    """Un état existe déjà à cet instant, avec un autre registre : rien n'est écrit, ni jugé sans être écrit."""
    world = World()
    decided(world)
    world.deals = (cash(NOW - timedelta(hours=1)),)
    world.account["captured_at"] = NOW
    refused(world, N.REGISTER_CONFLICT)
    assert kinds(world) == [K.OPENING_CAPITAL]
    del world.account["captured_at"]
    world.clock.advance(5)
    decided(world)
    assert kinds(world) == [K.OPENING_CAPITAL, K.MANUAL_DEPOSIT]


def test_a_lost_state_is_noticed_even_when_the_position_wrote_no_entry() -> None:
    """Sans commission, une position ouverte ne laisse aucune écriture ; sa perte latente a pu atteindre le budget."""
    world = World()
    world.open()
    world.deals = (deal(world.command),)
    refused(world, N.LEDGER_STATE_LOST)
    assert untouched(world)


@pytest.mark.parametrize(
    "change",
    [{"account_ref": B}, {"mandate_id": "m2-demo"}, {"cycle_id": "weekly-20260101"}, {"ledger_head_seq": 9}],
)
def test_the_last_state_must_belong_to_this_register(change: dict[str, Any]) -> None:
    world = World()
    decided(world)
    world.store.states[NOW] = world.store.states[NOW].model_copy(update=change)
    world.clock.advance(5)
    refused(world, N.LEDGER_REFUSED)


# --- mandat, cycle et registre --------------------------------------------------------------------------------------


def test_after_the_first_cycle_nothing_is_judged() -> None:
    world = World()
    world.clock.advance(7 * 86_400)
    refused(world, N.CYCLE_ENDED)


def test_before_the_first_cycle_nothing_is_judged() -> None:
    world = World()
    world.mandate = signed(cycle=weekly(starts_at=NOW + timedelta(hours=1)))
    refused(world, N.CYCLE_NOT_STARTED)


@pytest.mark.parametrize(
    "clause",
    [
        {"cycle": weekly(end_on_gain_pct=D(50))},
        {"cycle": weekly(end_on_loss_pct=D(50))},
        {"targets": ProfitTargets(on_target=ProfitOption.PAUSE_NEW_ENTRIES, pause_hours=24)},
    ],
)
def test_a_signed_clause_the_service_cannot_apply_judges_nothing(clause: dict[str, Any]) -> None:
    """Fin de cycle anticipée ou action sur objectif : jamais ignorées en silence."""
    world = World(mandate=signed(**clause))
    refused(world, N.MANDATE_UNSUPPORTED)
    assert untouched(world)


def test_the_service_never_opens_a_register() -> None:
    world = World()
    world.store = MemoryRegister()
    refused(world, N.REGISTER_NOT_OPENED)
    assert world.store.entries == []


def test_a_register_of_another_cycle_start_is_refused() -> None:
    """Un mandat renouvelé avec un autre départ ne reprend pas en silence le registre du précédent."""
    world = World()
    world.mandate = signed(cycle=weekly(kind=CycleKind.CONTINUOUS))
    refused(world, N.LEDGER_REFUSED)


def test_a_mandate_that_does_not_cite_the_account_judges_nothing() -> None:
    world = World()
    world.mandate = signed(account_refs=(B,))
    refused(world, N.LEDGER_REFUSED)


def test_a_register_of_another_mandate_is_refused() -> None:
    world = World()
    world.store = MemoryRegister(opening(signed(mandate_id="m2-demo")))
    refused(world, N.DEALS_REFUSED, DealCode.FOREIGN)


def test_a_broken_chain_is_refused() -> None:
    world = held_world()
    world.store.entries[0] = world.store.entries[0].model_copy(update={"amount": D(500)})
    refused(world, N.DEALS_REFUSED, DealCode.CONTRADICTION)


def test_an_expired_mandate_is_refused_by_its_rule() -> None:
    world = World(mandate=signed(valid_until=NOW - timedelta(minutes=1)))
    assert risk_rules.RULE_MANDATE_IN_FORCE in failed_rules(decided(world))


def test_the_loss_pause_uses_the_last_loss_of_the_register() -> None:
    """La perte vient d'être inscrite par ce jugement même : sa date compte déjà."""
    limits = signed().limits.model_copy(update={"pause_after_consecutive_losses": 1})
    for minutes, paused in ((29, True), (31, False)):
        world = World(mandate=signed(limits=limits))
        decided(world)
        world.deals = (deal(world.command), deal(None, profit=D("-2"), at=NOW - timedelta(minutes=minutes)))
        world.clock.advance(5)
        assert (risk_rules.RULE_LOSS_PAUSE in failed_rules(decided(world))) is paused


def test_a_partial_gain_does_not_break_a_losing_streak() -> None:
    other = uuid7()
    world = World()
    world.over["command_owners"] = {world.command: "m1-demo", other: "m1-demo"}
    decided(world)
    lost = (
        deal(other, position_ticket=444, at=NOW - timedelta(hours=3)),
        deal(None, position_ticket=444, profit=D("-2"), at=NOW - timedelta(hours=2)),
    )
    half = deal(None, profit=D("1"), volume_lots=D("0.01"), at=NOW - timedelta(minutes=40))
    world.deals = (*lost, deal(world.command), half)
    world.account["positions"] = (position(opened_at=NOW - timedelta(hours=1), volume_lots=D("0.01")),)
    world.clock.advance(5)
    decided(world)
    state = world.store.reading().last_state
    assert state is not None and state.consecutive_losses == 1


def test_the_position_of_another_mandate_adds_its_risk_but_not_its_result() -> None:
    world = World()
    world.over["command_owners"] = {world.command: "m2-demo"}
    world.open(profit=D("-25"))
    decided(world)
    state = world.store.reading().last_state
    assert state is not None and kinds(world) == [K.OPENING_CAPITAL]
    assert (state.unrealized_pnl, state.open_risk, state.trades_today) == (D(0), D("0.4"), 0)


def test_the_stop_out_level_of_the_account_reaches_the_ledger() -> None:
    world = World(account={"margin": D("500"), "margin_so_so_pct": D("20")})
    decided(world)
    state = world.store.reading().last_state
    assert state is not None and state.stop_out_emulated  # 100 USD pour 500 de marge : 20 %


def test_every_symbol_piece_and_the_server_clock_reach_the_risk_context(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[RiskReadings] = []

    def spy(i: TradeIntent, readings: RiskReadings, **over: Any) -> RiskContext:
        seen.append(readings)
        return risk_context(i, readings, **over)

    monkeypatch.setattr("traderia.control_service.judge.risk_context", spy)
    decided(World())
    assert [f.name for f in dataclasses.fields(seen[0]) if getattr(seen[0], f.name) is None] == []
