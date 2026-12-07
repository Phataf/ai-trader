"""C3 et ADR 0025 : registre en ajout seul, clôtures sans double comptage, budget de perte jamais remis à zéro."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from tests.factories import NOW
from traderia.core.contracts import (
    GENESIS_HASH,
    CycleClosure,
    CycleEndReason,
    CycleKind,
    DataOrigin,
    LedgerEntry,
    LedgerEntryKind,
    MandateLedgerState,
    PositionValuation,
    Side,
    loss_budget_consumed,
)
from traderia.core.signing import chain_hash

HASH = "f" * 64


def entry(**over: Any) -> LedgerEntry:
    base: dict[str, Any] = dict(
        entry_id=uuid4(),
        seq=5,
        recorded_at=NOW,
        effective_at=NOW,
        account_ref="xm-demo-a",
        mandate_id="m1-demo",
        mandate_version=1,
        cycle_id="2026-12",
        kind=LedgerEntryKind.REALIZED_PNL,
        amount=Decimal("3.5"),
        currency="USD",
        deal_ticket=1002,
        data_origin=DataOrigin.SIMULATED,
        prev_hash=HASH,
    )
    base.update(over)
    return LedgerEntry.model_validate(base)


def valuation(total: Decimal, at: Any = None) -> PositionValuation:
    return PositionValuation(
        position_ticket=3001,
        symbol="XAUUSD",
        side=Side.BUY,
        volume_lots=Decimal("0.01"),
        open_price=Decimal("4540"),
        mark_price=Decimal("4550"),
        unrealized_pnl=total,
        swap_accrued=Decimal("0"),
        valued_at=at or NOW,
    )


def closure(**over: Any) -> CycleClosure:
    base: dict[str, Any] = dict(
        closure_id=uuid4(),
        account_ref="xm-demo-a",
        mandate_id="m1-demo",
        mandate_version=1,
        cycle_id="2026-12",
        cycle_kind=CycleKind.MONTHLY,
        started_at=NOW - timedelta(days=30),
        ended_at=NOW,
        end_reason=CycleEndReason.SCHEDULE,
        first_entry_seq=0,
        last_entry_seq=10,
        ledger_head_hash=HASH,
        capital_start=Decimal("100"),
        realized_pnl=Decimal("12"),
        commissions=Decimal("-1"),
        swaps=Decimal("-0.5"),
        fees=Decimal("0"),
        manual_flows=Decimal("0"),
        balance_end=Decimal("110.5"),
        unrealized_carried_in=Decimal("0"),
        open_positions_end=(valuation(Decimal("4")),),
        unrealized_end=Decimal("4"),
        trading_result=Decimal("14.5"),
        mandate_net_performance_end=Decimal("10.5"),
        cumulative_net_loss_end=Decimal("0"),
        loss_budget_consumed_end=Decimal("0"),
        next_cycle_id="2027-01",
        data_origin=DataOrigin.SIMULATED,
    )
    base.update(over)
    return CycleClosure.model_validate(base)


def state(**over: Any) -> MandateLedgerState:
    base: dict[str, Any] = dict(
        account_ref="xm-demo-a",
        mandate_id="m1-demo",
        mandate_version=1,
        cycle_id="continu",
        cycle_kind=CycleKind.CONTINUOUS,
        mandate_started_at=NOW - timedelta(days=60),
        cycle_started_at=NOW - timedelta(days=30),
        as_of=NOW,
        ledger_head_seq=42,
        capital_reference=Decimal("100"),
        capital_start=Decimal("100"),
        cycle_realized_pnl=Decimal("150"),
        unrealized_pnl=Decimal("0"),
        reserve=Decimal("50"),
        sizing_capital=Decimal("100"),
        margin_used=Decimal("0"),
        open_risk=Decimal("0"),
        trades_today=0,
        consecutive_losses=0,
        mandate_net_performance=Decimal("150"),
        peak_performance_equity=Decimal("250"),
    )
    base.update(over)
    return MandateLedgerState.model_validate(base)


# --- écritures -----------------------------------------------------------------------------------------------


def test_first_entry_is_opening_capital_on_genesis() -> None:
    opening = dict(seq=0, kind=LedgerEntryKind.OPENING_CAPITAL, amount=Decimal("100"), deal_ticket=None)
    with pytest.raises(ValidationError, match="empreinte initiale"):
        entry(**opening)
    with pytest.raises(ValidationError, match="empreinte initiale"):
        entry(seq=0, prev_hash=GENESIS_HASH)
    ok = entry(
        seq=0, kind=LedgerEntryKind.OPENING_CAPITAL, amount=Decimal("100"), deal_ticket=None, prev_hash=GENESIS_HASH
    )
    assert ok.is_flow and not ok.is_performance
    with pytest.raises(ValidationError):
        entry(kind=LedgerEntryKind.OPENING_CAPITAL, amount=Decimal("100"))


def test_performance_entries_come_from_journal_deals() -> None:
    assert entry().is_performance
    with pytest.raises(ValidationError, match="journal"):
        entry(deal_ticket=None)


@pytest.mark.parametrize(
    ("kind", "amount"),
    [
        (LedgerEntryKind.MANUAL_DEPOSIT, "-5"),
        (LedgerEntryKind.MANUAL_WITHDRAWAL, "5"),
        (LedgerEntryKind.RESERVE_ALLOCATION, "-5"),
    ],
)
def test_flow_signs_are_enforced(kind: LedgerEntryKind, amount: str) -> None:
    with pytest.raises(ValidationError):
        entry(kind=kind, amount=Decimal(amount), deal_ticket=None)


def test_virtual_reset_exists_only_in_demo_and_real_flows_need_a_broker_deal() -> None:
    reset = entry(kind=LedgerEntryKind.VIRTUAL_RESET, amount=Decimal("40"), deal_ticket=None)
    assert reset.is_flow and not reset.is_performance
    with pytest.raises(ValidationError, match="démo"):
        entry(kind=LedgerEntryKind.VIRTUAL_RESET, amount=Decimal("40"), data_origin=DataOrigin.XM_REAL)
    with pytest.raises(ValidationError, match="courtier"):
        entry(kind=LedgerEntryKind.MANUAL_DEPOSIT, deal_ticket=None, data_origin=DataOrigin.XM_REAL)


def test_correction_is_a_new_entry_citing_the_corrected_one() -> None:
    with pytest.raises(ValidationError, match="corrects_entry_id"):
        entry(kind=LedgerEntryKind.CORRECTION, deal_ticket=None)
    with pytest.raises(ValidationError, match="corrected_kind"):
        entry(kind=LedgerEntryKind.CORRECTION, deal_ticket=None, corrects_entry_id=uuid4())
    fixed = entry(
        kind=LedgerEntryKind.CORRECTION,
        corrects_entry_id=uuid4(),
        corrected_kind=LedgerEntryKind.REALIZED_PNL,
        amount=Decimal("-0.4"),
    )
    assert fixed.corrects_entry_id


def test_correction_keeps_the_family_of_the_corrected_entry() -> None:
    perf = entry(kind=LedgerEntryKind.CORRECTION, corrects_entry_id=uuid4(), corrected_kind=LedgerEntryKind.SWAP)
    assert perf.is_performance and not perf.is_flow
    flow = entry(
        kind=LedgerEntryKind.CORRECTION,
        deal_ticket=None,
        corrects_entry_id=uuid4(),
        corrected_kind=LedgerEntryKind.MANUAL_DEPOSIT,
    )
    assert flow.is_flow and not flow.is_performance
    for target in (LedgerEntryKind.CORRECTION, LedgerEntryKind.OPENING_CAPITAL):
        with pytest.raises(ValidationError, match="écriture d'origine"):
            entry(kind=LedgerEntryKind.CORRECTION, corrects_entry_id=uuid4(), corrected_kind=target)
    with pytest.raises(ValidationError, match="corrected_kind"):
        entry(corrected_kind=LedgerEntryKind.SWAP)


def test_entries_record_past_facts_only() -> None:
    with pytest.raises(ValidationError, match="effective_at"):
        entry(effective_at=NOW + timedelta(seconds=1))
    assert entry(effective_at=NOW - timedelta(days=2)).effective_at < NOW


def test_ledger_chain_hash_links_each_entry_to_the_previous_one() -> None:
    first = entry(
        seq=0, kind=LedgerEntryKind.OPENING_CAPITAL, amount=Decimal("100"), deal_ticket=None, prev_hash=GENESIS_HASH
    )
    first = first.model_copy(update={"hash": chain_hash(first)})
    second = entry(seq=1, prev_hash=first.hash)
    assert chain_hash(second) != chain_hash(second.model_copy(update={"amount": Decimal("3.6")}))
    assert chain_hash(second) != chain_hash(second.model_copy(update={"prev_hash": GENESIS_HASH}))
    assert chain_hash(first) == chain_hash(first.model_copy(update={"hash": "f" * 64}))  # le hash n'est pas haché


# --- clôtures de cycle ---------------------------------------------------------------------------------------


def test_closure_balances_and_marks_open_positions_to_market() -> None:
    c = closure()
    assert c.equity_end == Decimal("114.5")
    with pytest.raises(ValidationError, match="solde de fin"):
        closure(balance_end=Decimal("111"))
    with pytest.raises(ValidationError, match="somme des valorisations"):
        closure(unrealized_end=Decimal("5"))
    with pytest.raises(ValidationError, match="instant de la clôture"):
        closure(open_positions_end=(valuation(Decimal("4"), NOW - timedelta(minutes=1)),))


def test_position_spanning_two_cycles_is_never_counted_twice() -> None:
    """Cycle 1 : latent +4 à la clôture. Cycle 2 : la position se ferme à +6 réalisés.
    Résultat du cycle 2 = 6 - 4 = 2 ; somme des deux cycles = 6, le résultat réel."""
    c1 = closure(
        realized_pnl=Decimal("0"),
        commissions=Decimal("0"),
        swaps=Decimal("0"),
        balance_end=Decimal("100"),
        trading_result=Decimal("4"),
        mandate_net_performance_end=Decimal("0"),
    )
    c2 = closure(
        cycle_id="2027-01",
        started_at=NOW,
        ended_at=NOW + timedelta(days=31),
        realized_pnl=Decimal("6"),
        commissions=Decimal("0"),
        swaps=Decimal("0"),
        balance_end=Decimal("106"),
        unrealized_carried_in=c1.unrealized_end,
        open_positions_end=(),
        unrealized_end=Decimal("0"),
        trading_result=Decimal("2"),
        mandate_net_performance_end=Decimal("6"),
    )
    assert c1.trading_result + c2.trading_result == Decimal("6")
    with pytest.raises(ValidationError, match="variation du latent"):
        closure(**{**c2.model_dump(), "closure_id": uuid4(), "trading_result": Decimal("6")})


@given(
    realized=st.lists(st.decimals(min_value=-50, max_value=50, places=2), min_size=1, max_size=8),
    latent=st.lists(st.decimals(min_value=-50, max_value=50, places=2), min_size=8, max_size=8),
)
def test_property_sum_of_cycle_results_equals_realized_plus_final_latent(
    realized: list[Decimal], latent: list[Decimal]
) -> None:
    carried, total = Decimal("0"), Decimal("0")
    for i, r in enumerate(realized):
        end_latent = latent[i] if i < len(realized) - 1 else Decimal("0")  # tout est fermé à la fin
        total += r + end_latent - carried
        carried = end_latent
    assert total == sum(realized, Decimal("0"))


def test_loss_budget_exhaustion_needs_a_total_reached() -> None:
    with pytest.raises(ValidationError, match="budget épuisé"):
        closure(end_reason=CycleEndReason.LOSS_BUDGET_EXHAUSTED)
    assert closure(
        end_reason=CycleEndReason.LOSS_BUDGET_EXHAUSTED,
        realized_pnl=Decimal("-30"),
        commissions=Decimal("0"),
        swaps=Decimal("0"),
        balance_end=Decimal("70"),
        open_positions_end=(),
        unrealized_end=Decimal("0"),
        trading_result=Decimal("-30"),
        mandate_net_performance_end=Decimal("-30"),
        cumulative_net_loss_end=Decimal("30"),
        loss_budget_consumed_end=Decimal("30"),
        loss_budget_total=Decimal("30"),
    ).next_cycle_id


# --- état courant et budget de perte -------------------------------------------------------------------------


def test_balance_equity_and_capitals_are_distinct() -> None:
    s = state(
        cycle_commissions=Decimal("-2"),
        cycle_swaps=Decimal("-1"),
        unrealized_pnl=Decimal("10"),
        peak_performance_equity=Decimal("260"),
    )
    assert s.balance == Decimal("247") and s.equity == Decimal("257")
    assert s.trading_capital == Decimal("207") and s.cycle_trading_result == Decimal("157")


def test_unrealized_gains_can_never_be_reserved() -> None:
    with pytest.raises(ValidationError, match="latent"):
        state(
            capital_start=Decimal("10"),
            cycle_realized_pnl=Decimal("0"),
            unrealized_pnl=Decimal("150"),
            reserve=Decimal("50"),
            mandate_net_performance=Decimal("0"),
        )


def test_sizing_capital_cannot_exceed_trading_capital() -> None:
    with pytest.raises(ValidationError, match="dimensionnement"):
        state(sizing_capital=Decimal("210"))


@pytest.mark.parametrize(
    ("net", "latent", "consumed"),
    [
        ("50", "-30", "0"),  # gains réalisés couvrant la perte latente
        ("-40", "30", "40"),  # un gain latent ne compense pas une perte réalisée
        ("-40", "-10", "50"),  # une perte latente consomme le budget
        ("0", "0", "0"),
    ],
)
def test_loss_budget_consumed_definition(net: str, latent: str, consumed: str) -> None:
    assert loss_budget_consumed(Decimal(net), Decimal(latent)) == Decimal(consumed)


def test_virtual_reset_does_not_erase_historical_losses() -> None:
    """Après une remise à niveau virtuelle, le capital du cycle repart de 100, mais la performance cumulée du mandat
    garde la perte de 60 : le budget consommé ne revient pas à zéro."""
    s = state(
        capital_start=Decimal("100"),
        cycle_realized_pnl=Decimal("0"),
        reserve=Decimal("0"),
        sizing_capital=Decimal("100"),
        mandate_net_performance=Decimal("-60"),
        virtual_resets_total=Decimal("60"),
        peak_performance_equity=Decimal("100"),
        loss_budget_total=Decimal("100"),
    )
    assert s.balance == Decimal("100")
    assert s.cumulative_net_loss == Decimal("60") and s.loss_budget_consumed == Decimal("60")
    assert s.loss_budget_remaining == Decimal("40") and s.drawdown == Decimal("60")


def test_reaching_the_loss_budget_requires_the_latch() -> None:
    exhausted = dict(
        cycle_realized_pnl=Decimal("0"),
        reserve=Decimal("0"),
        sizing_capital=Decimal("0"),
        capital_start=Decimal("0"),
        mandate_net_performance=Decimal("-100"),
        peak_performance_equity=Decimal("100"),
        loss_budget_total=Decimal("100"),
    )
    with pytest.raises(ValidationError, match="verrou"):
        state(**exhausted)
    locked = state(**exhausted, loss_budget_exhausted_at=NOW)
    assert locked.entries_locked_by_loss_budget and locked.loss_budget_remaining == Decimal("0")


def test_latch_stays_even_after_recovery() -> None:
    recovered = state(loss_budget_total=Decimal("100"), loss_budget_exhausted_at=NOW - timedelta(days=1))
    assert recovered.loss_budget_consumed == Decimal("0") and recovered.entries_locked_by_loss_budget


def test_headroom_accounts_for_open_risk_and_drawdown_is_flow_independent() -> None:
    s = state(
        open_risk=Decimal("5"),
        loss_budget_total=Decimal("30"),
        cycle_manual_flows=Decimal("1000"),
        sizing_capital=Decimal("100"),
    )
    assert s.loss_budget_headroom == Decimal("25")
    assert s.performance_equity == Decimal("250") and s.drawdown == Decimal("0")


def test_peak_must_dominate_current_performance_equity() -> None:
    with pytest.raises(ValidationError, match="plus haut"):
        state(peak_performance_equity=Decimal("200"))


def test_ledger_refusals_and_edge_values() -> None:
    with pytest.raises(ValidationError, match="historique externe"):
        entry(data_origin=DataOrigin.EXTERNAL_HISTORICAL)
    with pytest.raises(ValidationError, match="ended_at"):
        closure(ended_at=NOW - timedelta(days=30))
    with pytest.raises(ValidationError, match="plage d'écritures"):
        closure(first_entry_seq=11)
    with pytest.raises(ValidationError, match="perte nette cumulée"):
        closure(cumulative_net_loss_end=Decimal("1"))
    with pytest.raises(ValidationError, match="budget de perte consommé"):
        closure(loss_budget_consumed_end=Decimal("1"))
    with pytest.raises(ValidationError, match="as_of"):
        state(cycle_started_at=NOW + timedelta(days=1))
    with pytest.raises(ValidationError, match="postérieur à as_of"):
        state(loss_budget_total=Decimal("500"), loss_budget_exhausted_at=NOW + timedelta(days=1))
    s = state()
    assert s.loss_budget_remaining is None and s.loss_budget_headroom is None
    assert s.drawdown_fraction == Decimal("0")
