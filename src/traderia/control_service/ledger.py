"""Registre virtuel à l'instant d'une lecture : les écritures qui manquent et l'état qui en résulte. Fonction pure.

- **Un seul instant** : celui de la lecture du compte. Des positions et des transactions d'instants différents sont
  refusées ; la lecture suivante les accorde d'elle-même, et rien n'a été écrit entre-temps.
- **Ordres en attente** : leur risque et leur marge comptent déjà. Le courtier ne compte leur marge qu'à l'exécution.
- **Dernier état connu** : il porte seul le plus haut et le verrou du budget de perte, qu'une perte latente a pu
  atteindre. S'il manque alors que le registre a vécu, rien n'est jugé : jamais un état neuf.
- **Premier cycle seulement** : sa clôture attend l'ADR 0042. Un mandat qui prévoit une fin anticipée ou une action
  sur objectif n'est pas jugé, car rien ici ne sait encore appliquer ces clauses signées.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Final
from uuid import UUID

from traderia.control.risk.assemble import LedgerReading, RiskAssemblyLimits, SymbolMeasures
from traderia.control_service.outcomes import JudgementStoppedError, NotJudgedCode, ReadPiece
from traderia.control_service.ports import RegisterReading, RestingOrder, SymbolFacts
from traderia.core.contracts import (
    AccountSnapshot,
    DealRecord,
    LedgerEntry,
    Mandate,
    MandateLedgerState,
    PositionState,
    PositionValuation,
    Side,
)
from traderia.core.contracts.enums import DealKind, ProfitOption
from traderia.cycles.deals import (
    AccountKey,
    DealBook,
    DealLedgerError,
    check_positions,
    new_entries,
    read_deals,
    trades_today,
)
from traderia.cycles.exposure import Exposure, ExposureUnknownError, open_risk
from traderia.cycles.ledger_view import LedgerCarry, LedgerSnapshot, LedgerViewError, last_loss_at, ledger_state
from traderia.cycles.schedule import CycleCalendar, CycleScheduleError, CycleWindow, cycle_window, first_cycle_start

ZERO: Final = Decimal("0")
N = NotJudgedCode


@dataclass(frozen=True, slots=True, kw_only=True)
class LedgerFacts:
    mandate: Mandate
    account: AccountSnapshot  # du compte jugé, déjà vérifié
    resting: tuple[RestingOrder, ...]
    deals: tuple[DealRecord, ...]
    owners: Mapping[UUID, str]
    symbols: Mapping[str, SymbolFacts]
    measures: Mapping[str, SymbolMeasures]


@dataclass(frozen=True, slots=True)
class Seen:
    """Ce qu'un calcul antérieur a vu et que le registre ne porte peut-être pas encore."""

    peak: Decimal | None = None
    exhausted_at: datetime | None = None

    def with_state(self, state: MandateLedgerState) -> Seen:
        locked = [at for at in (self.exhausted_at, state.loss_budget_exhausted_at) if at is not None]
        return Seen(
            peak=max(self.peak or ZERO, state.peak_performance_equity),
            exhausted_at=min(locked) if locked else None,
        )


@dataclass(frozen=True, slots=True)
class LedgerStep:
    added: tuple[LedgerEntry, ...]
    reading: LedgerReading


def current_window(mandate: Mandate, *, now: datetime, calendar: CycleCalendar) -> CycleWindow:
    cycle = mandate.cycle
    early_end = cycle.end_on_gain_pct is not None or cycle.end_on_loss_pct is not None
    if early_end or mandate.targets.on_target is not ProfitOption.CONTINUE:
        raise JudgementStoppedError(N.MANDATE_UNSUPPORTED)
    try:
        start = first_cycle_start(cycle, valid_from=mandate.valid_from, calendar=calendar)
        window = cycle_window(cycle, first_start=start, at=now, calendar=calendar)
    except CycleScheduleError as error:
        raise JudgementStoppedError(N.LEDGER_REFUSED) from error
    if window is None:
        raise JudgementStoppedError(N.CYCLE_NOT_STARTED)
    if window.index != 0:
        raise JudgementStoppedError(N.CYCLE_ENDED)
    return window


def ledger_step(
    facts: LedgerFacts,
    register: RegisterReading,
    *,
    seen: Seen,
    now: datetime,
    calendar: CycleCalendar,
    limits: RiskAssemblyLimits,
) -> LedgerStep:
    mandate, as_of = facts.mandate, facts.account.captured_at
    window = current_window(mandate, now=now, calendar=calendar)
    entries, last = register.entries, register.last_state
    if not entries:
        raise JudgementStoppedError(N.REGISTER_NOT_OPENED)
    if entries[0].cycle_id != window.cycle_id:
        raise JudgementStoppedError(N.LEDGER_REFUSED)
    try:
        book = _book(facts, opened_at=entries[0].effective_at)
        added = new_entries(book, register=entries, mandate=mandate, window=window, recorded_at=now)
    except DealLedgerError as error:
        raise JudgementStoppedError(N.DEALS_REFUSED, error.code) from error
    _check_last_state(last, entries, book, window, as_of)
    extended = (*entries, *added)
    snapshot = LedgerSnapshot(
        as_of=as_of,
        valuations=_valuations(facts, book),
        open_trades=book.open_trades,
        margin_used=facts.account.margin + _resting_margin(facts, now, limits),
        open_risk=_open_risk(facts, now, limits),
        trades_today=trades_today(book, as_of=as_of),
        stop_out_level_pct=facts.account.margin_so_so_pct,
    )
    try:
        state = ledger_state(
            entries=extended, mandate=mandate, window=window, snapshot=snapshot, carry=_carry(last, seen)
        )
    except LedgerViewError as error:
        raise JudgementStoppedError(N.LEDGER_REFUSED) from error
    return LedgerStep(
        added=added,
        reading=LedgerReading(state=state, last_loss_at=last_loss_at(extended)),
    )


def _book(facts: LedgerFacts, *, opened_at: datetime) -> DealBook:
    account = facts.account
    book = read_deals(
        facts.deals,
        account=AccountKey(account.account_ref, account.login, account.server, account.currency),
        mandate_id=facts.mandate.mandate_id,
        owners=facts.owners,
        opened_at=opened_at,
        as_of=account.captured_at,
    )
    check_positions(book, account.positions)
    return book


def _check_last_state(
    last: MandateLedgerState | None,
    entries: tuple[LedgerEntry, ...],
    book: DealBook,
    window: CycleWindow,
    as_of: datetime,
) -> None:
    if last is None:
        # Une position du mandat suffit : sans commission, elle n'a laissé aucune écriture.
        if len(entries) > 1 or any(d.kind is DealKind.TRADE for d in book.own):
            raise JudgementStoppedError(N.LEDGER_STATE_LOST)
        return
    wanted = (book.account.account_ref, book.mandate_id, window.cycle_id)
    if (last.account_ref, last.mandate_id, last.cycle_id) != wanted or last.ledger_head_seq > entries[-1].seq:
        raise JudgementStoppedError(N.LEDGER_REFUSED)
    if last.as_of > as_of:
        raise JudgementStoppedError(N.READING_OUTDATED)


def _carry(last: MandateLedgerState | None, seen: Seen) -> LedgerCarry:
    """Un verrou déjà inscrit garde son heure."""
    if last is None:
        return LedgerCarry(peak_performance_equity=seen.peak, loss_budget_exhausted_at=seen.exhausted_at)
    return LedgerCarry(
        unrealized_carried_in=last.unrealized_carried_in,
        peak_performance_equity=max(last.peak_performance_equity, seen.peak or ZERO),
        targets_reached_pct=last.targets_reached_pct,
        loss_budget_exhausted_at=last.loss_budget_exhausted_at or seen.exhausted_at,
    )


def _valuations(facts: LedgerFacts, book: DealBook) -> tuple[PositionValuation, ...]:
    """Positions du mandat. Le latent est celui du courtier ; le prix de marque l'accompagne sans le recalculer."""
    own = {p.position_ticket for p in book.positions if p.mandate_id == book.mandate_id}
    return tuple(_valuation(p, facts) for p in facts.account.positions if p.position_ticket in own)


def _valuation(position: PositionState, facts: LedgerFacts) -> PositionValuation:
    symbol = facts.symbols.get(position.symbol)
    tick = symbol.tick if symbol else None
    if tick is None or (tick.account_ref, tick.symbol) != (facts.account.account_ref, position.symbol):
        raise JudgementStoppedError(N.EXPOSURE_UNKNOWN, ReadPiece.POSITION_PRICE)
    return PositionValuation(
        position_ticket=position.position_ticket,
        symbol=position.symbol,
        side=position.side,
        volume_lots=position.volume_lots,
        open_price=position.open_price,
        mark_price=tick.bid if position.side is Side.BUY else tick.ask,
        unrealized_pnl=position.profit,
        swap_accrued=position.swap,
        valued_at=facts.account.captured_at,
    )


def _resting_margin(facts: LedgerFacts, now: datetime, limits: RiskAssemblyLimits) -> Decimal:
    total = ZERO
    for order in facts.resting:
        symbol = facts.symbols.get(order.symbol)
        margin = (symbol.margins or {}).get(order.side) if symbol else None
        if (
            margin is None
            or (margin.account_ref, margin.symbol, margin.side) != (facts.account.account_ref, order.symbol, order.side)
            or margin.per_lot <= ZERO
            or not limits.recent(margin.measured_at, now, limits.margin_max_age_seconds)
        ):
            raise JudgementStoppedError(N.EXPOSURE_UNKNOWN, ReadPiece.RESTING_MARGIN)
        total += margin.per_lot * order.volume_lots
    return total


def _open_risk(facts: LedgerFacts, now: datetime, limits: RiskAssemblyLimits) -> Decimal:
    """Toutes les positions du compte et ses ordres en attente. Une pièce périmée ou étrangère compte comme absente."""
    origin = facts.account.data_origin
    specs = {
        name: s.spec
        for name, s in facts.symbols.items()
        if s.spec is not None
        and s.spec.data_origin is origin
        and limits.recent(s.spec.captured_at, now, limits.spec_max_age_seconds)
    }
    costs = {
        name: m.cost_per_lot
        for name, m in facts.measures.items()
        if m.cost_per_lot is not None
        and (m.account_ref, m.symbol, m.data_origin) == (facts.account.account_ref, name, origin)
        and limits.recent(m.measured_at, now, limits.measures_max_age_seconds)
    }
    exposures = [Exposure.of(p) for p in facts.account.positions]
    exposures += [
        Exposure(symbol=o.symbol, side=o.side, volume_lots=o.volume_lots, entry=o.price, stop=o.stop_loss)
        for o in facts.resting
    ]
    try:
        return open_risk(exposures, account_ref=facts.account.account_ref, specs=specs, costs=costs)
    except ExposureUnknownError as error:
        raise JudgementStoppedError(N.EXPOSURE_UNKNOWN, error.code) from error
