"""État du registre virtuel du mandat reconstruit depuis les écritures chaînées (jalon 1.6, incrément 4 ; ADR 0021,
0025 ; AC1-17).

La vue ne lit que le registre en ajout seul et les faits de marché fournis : elle n'émet rien, ne ferme rien, ne
déplace aucun fonds. Les écritures d'un cycle sont celles qui portent son ``cycle_id`` (une transaction constatée après
une clôture appartient au cycle ouvert, jamais à un cycle clos).
"""

from __future__ import annotations

import tomllib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from tests.contract.test_ledger import valuation
from tests.factories import mandate
from traderia.control.risk.sizing import sizing_capital as risk_sizing_capital
from traderia.core.contracts import (
    DataOrigin,
    FinancialCycle,
    LedgerEntry,
    LedgerEntryKind,
    LossBudget,
    Mandate,
    SizingRules,
)
from traderia.core.contracts.enums import CycleKind, SizingBase
from traderia.core.contracts.ledger import GENESIS_HASH, loss_budget_consumed
from traderia.core.signing import chain_hash
from traderia.cycles.ledger_view import LedgerCarry, LedgerSnapshot, LedgerViewError, ledger_state
from traderia.cycles.schedule import CycleWindow

ROOT = Path(__file__).resolve().parents[2]
K = LedgerEntryKind
OPENED = datetime(2026, 12, 1, tzinfo=UTC)
PREVIOUS = CycleWindow("weekly-20261201", 0, OPENED, datetime(2026, 12, 7, tzinfo=UTC))
CURRENT = CycleWindow("weekly-20261207", 1, datetime(2026, 12, 7, tzinfo=UTC), datetime(2026, 12, 14, tzinfo=UTC))
AS_OF = datetime(2026, 12, 9, 12, tzinfo=UTC)
WEEKLY = FinancialCycle(kind=CycleKind.WEEKLY)
D = Decimal


def m(**over: Any) -> Mandate:
    base: dict[str, Any] = {"cycle": WEEKLY}
    base.update(over)
    return mandate(**base)


class Chain:
    """Registre chaîné de test : séquence et empreintes exactes, comme ``ContractStore.ledger`` les relit."""

    def __init__(self, opening: str = "100", origin: DataOrigin = DataOrigin.SIMULATED) -> None:
        self.entries: list[LedgerEntry] = []
        self.origin = origin
        self.add(K.OPENING_CAPITAL, opening, cycle=PREVIOUS, at=OPENED)

    def add(
        self,
        kind: LedgerEntryKind,
        amount: str,
        *,
        cycle: CycleWindow = CURRENT,
        at: datetime | None = None,
        trade: UUID | None = None,
        **over: Any,
    ) -> LedgerEntry:
        when = at or cycle.started_at + timedelta(hours=len(self.entries) + 1)
        performance = kind in (K.REALIZED_PNL, K.COMMISSION, K.SWAP, K.FEE) or over.get("corrected_kind") in (
            K.REALIZED_PNL,
            K.COMMISSION,
            K.SWAP,
            K.FEE,
        )
        draft = LedgerEntry.model_validate(
            {
                "entry_id": uuid4(),
                "seq": len(self.entries),
                "recorded_at": when,
                "effective_at": when,
                "account_ref": "xm-demo-a",
                "mandate_id": "m1-demo",
                "mandate_version": 1,
                "cycle_id": cycle.cycle_id,
                "kind": kind,
                "amount": D(amount),
                "currency": "USD",
                "trade_id": trade,
                "deal_ticket": 1000 + len(self.entries) if performance else None,
                "data_origin": self.origin,
                "prev_hash": self.entries[-1].hash if self.entries else GENESIS_HASH,
                **over,
            }
        )
        entry = draft.model_copy(update={"hash": chain_hash(draft)})
        self.entries.append(entry)
        return entry


def facts(**over: Any) -> LedgerSnapshot:
    """Compte sans position : chaque fait est donné, aucun n'est supposé."""
    base: dict[str, Any] = {
        "as_of": AS_OF,
        "valuations": (),
        "open_trades": frozenset(),
        "margin_used": D(0),
        "open_risk": D(0),
        "trades_today": 0,
    }
    return LedgerSnapshot(**{**base, **over})


def state(chain: Chain, *, mandate_: Mandate | None = None, **over: Any) -> Any:
    snapshot = facts(**{k: v for k, v in over.items() if k in SNAPSHOT_FIELDS})
    carry = over.get("carry", LedgerCarry())
    return ledger_state(entries=chain.entries, mandate=mandate_ or m(), window=CURRENT, snapshot=snapshot, carry=carry)


SNAPSHOT_FIELDS = {"valuations", "open_trades", "margin_used", "open_risk", "trades_today", "stop_out_level_pct"}


# --- solde, cycles, familles -------------------------------------------------------------------------------------


def test_an_opening_alone_gives_the_reference_capital() -> None:
    s = state(Chain())
    assert (s.capital_start, s.balance, s.equity, s.sizing_capital, s.ledger_head_seq) == (
        D(100),
        D(100),
        D(100),
        D(100),
        0,
    )
    assert (s.cycle_id, s.cycle_kind, s.cycle_started_at, s.mandate_started_at) == (
        CURRENT.cycle_id,
        CycleKind.WEEKLY,
        CURRENT.started_at,
        OPENED,
    )
    assert s.as_of == AS_OF and s.mandate_net_performance == 0 and s.loss_budget_consumed == 0


def test_entries_of_the_current_cycle_go_to_their_family() -> None:
    chain = Chain()
    t1 = uuid4()
    chain.add(K.REALIZED_PNL, "6", trade=t1)
    chain.add(K.COMMISSION, "-0.4", trade=t1)
    chain.add(K.SWAP, "-0.1", trade=t1)
    chain.add(K.FEE, "-0.2")
    chain.add(K.MANUAL_DEPOSIT, "50")
    s = state(chain)
    assert (s.cycle_realized_pnl, s.cycle_commissions, s.cycle_swaps, s.cycle_fees) == (
        D(6),
        D("-0.4"),
        D("-0.1"),
        D("-0.2"),
    )
    assert s.cycle_manual_flows == D(50)
    assert s.balance == D("155.3")
    assert s.mandate_net_performance == D("5.3")  # les flux ne sont jamais de la performance


def test_earlier_cycles_roll_into_the_starting_capital() -> None:
    chain = Chain()
    chain.add(K.REALIZED_PNL, "-8", cycle=PREVIOUS, trade=uuid4())
    chain.add(K.MANUAL_WITHDRAWAL, "-10", cycle=PREVIOUS)
    chain.add(K.REALIZED_PNL, "3", trade=uuid4())
    s = state(chain)
    assert s.capital_start == D(82)
    assert s.cycle_realized_pnl == D(3) and s.cycle_manual_flows == 0
    assert s.mandate_net_performance == D(-5)


def test_a_late_deal_counts_in_the_open_cycle_by_its_cycle_id() -> None:
    chain = Chain()
    chain.add(K.REALIZED_PNL, "4", cycle=CURRENT, at=CURRENT.started_at - timedelta(hours=1), trade=uuid4())
    s = state(chain)
    assert s.capital_start == D(100) and s.cycle_realized_pnl == D(4)


def test_a_correction_keeps_the_family_of_the_corrected_entry() -> None:
    chain = Chain()
    wrong = chain.add(K.REALIZED_PNL, "5", trade=uuid4())
    chain.add(K.CORRECTION, "-2", corrects_entry_id=wrong.entry_id, corrected_kind=K.REALIZED_PNL)
    flow = chain.add(K.MANUAL_DEPOSIT, "20")
    chain.add(K.CORRECTION, "-5", corrects_entry_id=flow.entry_id, corrected_kind=K.MANUAL_DEPOSIT)
    s = state(chain)
    assert s.cycle_realized_pnl == D(3) and s.mandate_net_performance == D(3)
    assert s.cycle_manual_flows == D(15)


def test_a_virtual_reset_restarts_the_cycle_capital_without_erasing_losses() -> None:
    chain = Chain()
    chain.add(K.REALIZED_PNL, "-30", cycle=PREVIOUS, trade=uuid4())
    chain.add(K.VIRTUAL_RESET, "30", at=CURRENT.started_at)
    s = state(chain, mandate_=m(cycle=FinancialCycle(kind=CycleKind.WEEKLY, virtual_reset_in_demo=True)))
    assert s.capital_start == D(100) and s.balance == D(100)
    assert s.virtual_resets_total == D(30)
    assert s.mandate_net_performance == D(-30) and s.cumulative_net_loss == D(30)
    assert s.loss_budget_consumed == D(30)


def test_a_virtual_reset_is_refused_when_the_mandate_does_not_provide_for_it() -> None:
    chain = Chain()
    chain.add(K.VIRTUAL_RESET, "10", at=CURRENT.started_at)
    with pytest.raises(LedgerViewError, match="remise à niveau"):
        state(chain)


def test_the_reserve_comes_out_of_sizing_only() -> None:
    chain = Chain()
    chain.add(K.REALIZED_PNL, "40", cycle=PREVIOUS, trade=uuid4())
    chain.add(K.RESERVE_ALLOCATION, "20")
    chain.add(K.RESERVE_RELEASE, "5")
    s = state(chain, mandate_=m(sizing=SizingRules(base=SizingBase.CURRENT_CAPITAL)))
    assert s.reserve == D(15)
    assert s.balance == D(140)  # mouvement interne : le solde ne change pas
    assert s.trading_capital == D(125) and s.sizing_capital == D(125)


def test_unrealized_and_carried_unrealized_are_kept_apart() -> None:
    s = state(
        Chain(),
        valuations=(valuation(D(7), AS_OF), valuation(D(-2), AS_OF)),
        carry=LedgerCarry(unrealized_carried_in=D(3)),
    )
    assert s.unrealized_pnl == D(5) and s.unrealized_carried_in == D(3)
    assert s.equity == D(105) and s.cycle_trading_result == D(2)


def test_market_facts_are_reported_as_given() -> None:
    s = state(Chain(), margin_used=D(12), open_risk=D("1.5"), trades_today=3)
    assert (s.margin_used, s.open_risk, s.trades_today) == (D(12), D("1.5"), 3)


# --- dimensionnement plafonné (ADR 0021, AC1-33) ------------------------------------------------------------------


def test_capital_above_the_cap_does_not_raise_the_sizing_capital() -> None:
    chain = Chain()
    chain.add(K.REALIZED_PNL, "150", trade=uuid4())
    s = state(chain)
    assert s.trading_capital == D(250)
    assert s.sizing_capital == D(100)  # référence x 1 par défaut


@settings(max_examples=2_000, deadline=None)
@given(
    gain=st.decimals(min_value=-99, max_value=900, places=2),
    reserve=st.decimals(min_value=0, max_value=50, places=2),
    base=st.sampled_from(list(SizingBase)),
    multiple=st.decimals(min_value=1, max_value=10, places=1),
)
def test_sizing_capital_matches_the_risk_engine_formula(
    gain: Decimal, reserve: Decimal, base: SizingBase, multiple: Decimal
) -> None:
    chain = Chain()
    chain.add(K.REALIZED_PNL, str(gain), cycle=PREVIOUS, trade=uuid4())
    if reserve and gain + 100 >= reserve:
        chain.add(K.RESERVE_ALLOCATION, str(reserve))
    rules = SizingRules(base=base, cap_multiple=multiple)
    s = state(chain, mandate_=m(sizing=rules))
    expected = risk_sizing_capital(
        trading_capital=s.trading_capital, capital_reference=s.capital_reference, rules=rules
    )
    assert s.sizing_capital == expected  # une seule formule, celle du Risk Engine


# --- budget de perte, plus haut, série de pertes, stop-out émulé ---------------------------------------------------


def test_reaching_the_loss_budget_sets_the_lock_at_the_snapshot() -> None:
    chain = Chain()
    chain.add(K.REALIZED_PNL, "-20", trade=uuid4())
    s = state(chain, mandate_=m(loss_budget=LossBudget(total_usd=D(25))), valuations=(valuation(D(-6), AS_OF),))
    assert s.loss_budget_consumed == D(26) and s.loss_budget_total == D(25)
    assert s.loss_budget_exhausted_at == AS_OF and s.entries_locked_by_loss_budget


def test_the_lock_stays_after_a_recovery() -> None:
    locked_at = AS_OF - timedelta(days=1)
    chain = Chain()
    chain.add(K.REALIZED_PNL, "30", trade=uuid4())
    s = state(
        chain,
        mandate_=m(loss_budget=LossBudget(total_usd=D(25))),
        carry=LedgerCarry(loss_budget_exhausted_at=locked_at),
    )
    assert s.loss_budget_exhausted_at == locked_at


def test_the_peak_never_goes_down() -> None:
    chain = Chain()
    chain.add(K.REALIZED_PNL, "-10", trade=uuid4())
    assert state(chain, carry=LedgerCarry(peak_performance_equity=D(130))).peak_performance_equity == D(130)
    assert state(chain).peak_performance_equity == D(100)  # jamais sous la référence
    up = Chain()
    up.add(K.REALIZED_PNL, "12", trade=uuid4())
    assert state(up, carry=LedgerCarry(peak_performance_equity=D(105))).peak_performance_equity == D(112)


def test_consecutive_losses_count_trailing_losing_trades_across_cycles() -> None:
    chain = Chain()
    chain.add(K.REALIZED_PNL, "5", cycle=PREVIOUS, trade=uuid4())
    chain.add(K.REALIZED_PNL, "-1", cycle=PREVIOUS, trade=uuid4())
    t = uuid4()
    chain.add(K.REALIZED_PNL, "0.5", trade=t)
    chain.add(K.COMMISSION, "-0.7", trade=t)  # gagnant brut, perdant net : une perte
    chain.add(K.FEE, "-0.1")  # frais sans trade : n'interrompt ni ne prolonge la série
    assert state(chain).consecutive_losses == 2


def test_a_trade_still_open_may_add_a_loss_but_never_breaks_the_streak() -> None:
    chain, running = Chain(), uuid4()
    chain.add(K.REALIZED_PNL, "-1", trade=uuid4())
    chain.add(K.REALIZED_PNL, "-1", trade=uuid4())
    chain.add(K.REALIZED_PNL, "0.2", trade=running)  # petite sortie partielle gagnante
    assert state(chain, open_trades=frozenset({running})).consecutive_losses == 2  # la suite peut encore perdre
    assert state(chain).consecutive_losses == 0  # fermé gagnant : la série est finie
    chain.add(K.REALIZED_PNL, "-3", trade=running)  # deuxième sortie partielle, perdante
    assert state(chain, open_trades=frozenset({running})).consecutive_losses == 3


def test_an_open_trade_without_a_result_is_not_a_loss() -> None:
    chain, running = Chain(), uuid4()
    chain.add(K.REALIZED_PNL, "-1", trade=uuid4())
    chain.add(K.COMMISSION, "-0.1", trade=running)
    assert state(chain, open_trades=frozenset({running})).consecutive_losses == 1


@pytest.mark.parametrize("field", ["valuations", "open_trades", "margin_used", "open_risk", "trades_today"])
def test_no_fact_of_the_account_has_a_default(field: str) -> None:
    """Un oubli compterait comme « rien d'ouvert » : il doit échouer tout de suite."""
    given_facts = {k: v for k, v in {f: getattr(facts(), f) for f in SNAPSHOT_FIELDS}.items() if k != field}
    with pytest.raises(TypeError, match=field):
        LedgerSnapshot(as_of=AS_OF, **given_facts)


def test_stop_out_is_emulated_at_the_account_level() -> None:
    assert state(Chain(), margin_used=D(200), stop_out_level_pct=D(50)).stop_out_emulated is True  # 100/200 = 50 %
    assert state(Chain(), margin_used=D(100), stop_out_level_pct=D(50)).stop_out_emulated is False
    assert state(Chain(), margin_used=D(0), stop_out_level_pct=D(50)).stop_out_emulated is False
    assert state(Chain(), margin_used=D(500)).stop_out_emulated is False  # niveau inconnu : rien d'émulé


def test_targets_reached_are_carried() -> None:
    assert state(Chain(), carry=LedgerCarry(targets_reached_pct=(D(25),))).targets_reached_pct == (D(25),)


# --- refus -------------------------------------------------------------------------------------------------------


def test_an_empty_ledger_is_refused() -> None:
    chain = Chain()
    chain.entries.clear()
    with pytest.raises(LedgerViewError, match="vide"):
        state(chain)


@pytest.mark.parametrize("field", ["account_ref", "mandate_id"])
def test_an_entry_of_another_register_is_refused(field: str) -> None:
    chain = Chain()
    other: dict[str, Any] = {field: "xm-demo-b" if field == "account_ref" else "m2-demo"}
    chain.add(K.REALIZED_PNL, "1", trade=uuid4(), **other)
    with pytest.raises(LedgerViewError, match="registre"):
        state(chain)


def test_a_broken_chain_is_refused() -> None:
    chain = Chain()
    chain.add(K.REALIZED_PNL, "1", trade=uuid4())
    chain.entries[1] = chain.entries[1].model_copy(update={"amount": D(1000)})  # empreinte devenue fausse
    with pytest.raises(LedgerViewError, match="chaîne"):
        state(chain)
    gap = Chain()
    gap.add(K.REALIZED_PNL, "1", trade=uuid4())
    gap.add(K.REALIZED_PNL, "1", trade=uuid4())
    del gap.entries[1]
    with pytest.raises(LedgerViewError, match="chaîne"):
        state(gap)


def test_an_entry_of_an_earlier_cycle_after_the_current_one_is_refused() -> None:
    chain = Chain()
    chain.add(K.REALIZED_PNL, "1", trade=uuid4())
    chain.add(K.REALIZED_PNL, "1", trade=uuid4(), cycle=PREVIOUS, at=AS_OF)  # plage du cycle précédent rouverte
    with pytest.raises(LedgerViewError, match="autre cycle"):
        state(chain)


def test_a_snapshot_before_the_cycle_or_a_naive_instant_is_refused() -> None:
    chain = Chain()
    with pytest.raises(LedgerViewError):
        ledger_state(
            entries=chain.entries,
            mandate=m(),
            window=CURRENT,
            snapshot=facts(as_of=CURRENT.started_at - timedelta(seconds=1)),
            carry=LedgerCarry(),
        )
    with pytest.raises(LedgerViewError, match="UTC"):
        ledger_state(
            entries=chain.entries,
            mandate=m(),
            window=CURRENT,
            snapshot=facts(as_of=datetime(2026, 12, 9)),  # noqa: DTZ001
            carry=LedgerCarry(),
        )


def test_an_entry_after_the_snapshot_is_refused() -> None:
    chain = Chain()
    chain.add(K.REALIZED_PNL, "1", trade=uuid4(), at=AS_OF + timedelta(minutes=1))
    with pytest.raises(LedgerViewError, match="postérieure"):
        state(chain)


# --- propriété : les définitions de l'ADR 0025 tiennent sur des registres générés ---------------------------------

AMOUNTS = st.decimals(min_value=-40, max_value=40, places=2).filter(lambda d: d != 0)
STEPS = st.lists(
    st.tuples(
        st.sampled_from([K.REALIZED_PNL, K.COMMISSION, K.MANUAL_DEPOSIT, K.MANUAL_WITHDRAWAL]), AMOUNTS, st.booleans()
    ),
    max_size=25,
)


@settings(max_examples=2_000, deadline=None)
@given(steps=STEPS, latent=st.decimals(min_value=-30, max_value=30, places=2))
def test_generated_registers_respect_the_adr_0025_definitions(
    steps: list[tuple[LedgerEntryKind, Decimal, bool]], latent: Decimal
) -> None:
    chain = Chain()
    ordered = sorted(steps, key=lambda step: not step[2])  # cycle précédent d'abord, comme dans un vrai registre
    for kind, amount, previous in ordered:
        signed = abs(amount) if kind is K.MANUAL_DEPOSIT else -abs(amount) if kind is K.MANUAL_WITHDRAWAL else amount
        chain.add(kind, str(signed), cycle=PREVIOUS if previous else CURRENT, trade=uuid4())
    s = state(chain, valuations=(valuation(latent, AS_OF),))  # jamais de refus : aucune réserve, chaîne valide
    performance = sum((e.amount for e in chain.entries if e.is_performance), D(0))
    everything = sum((e.amount for e in chain.entries), D(0))
    assert s.mandate_net_performance == performance
    assert s.balance == everything
    assert s.loss_budget_consumed == loss_budget_consumed(performance, latent)
    assert s.sizing_capital <= max(s.trading_capital, D(0))
    assert s.peak_performance_equity >= max(s.performance_equity, s.capital_reference)


def test_the_cycles_import_contract_is_declared() -> None:
    contracts = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["importlinter"][
        "contracts"
    ]
    mine = [c for c in contracts if c.get("source_modules") == ["traderia.cycles"]]
    assert len(mine) == 1 and mine[0]["type"] == "forbidden"
    assert {"traderia.mt5", "traderia.control", "traderia.vault", "traderia.agent"} <= set(mine[0]["forbidden_modules"])


def test_replace_keeps_snapshots_immutable() -> None:
    snapshot = facts()
    with pytest.raises(AttributeError):
        snapshot.as_of = AS_OF + timedelta(1)  # type: ignore[misc]
    assert replace(snapshot, trades_today=2).trades_today == 2
