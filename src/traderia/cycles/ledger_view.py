"""État du registre virtuel du mandat, reconstruit depuis les écritures chaînées (jalon 1.6, incrément 4 ; ADR 0021 et
0025 ; AC1-17).

La vue lit le registre en ajout seul (déjà relu et vérifié par ``ContractStore.ledger``, revérifié ici) et les faits de
marché fournis par l'appelant ; elle rend un ``MandateLedgerState``. Elle n'émet aucun ordre, ne ferme aucune
position, ne déplace aucun fonds et ne touche aucune fenêtre d'évaluation (règles absolues 1 et 12).

- Familles par ``effective_kind`` : une correction compte dans la famille de l'écriture corrigée.
- Appartenance à un cycle par ``cycle_id`` : une transaction constatée après une clôture est écrite dans le cycle
  ouvert et y reste (ADR 0025). Les écritures des cycles antérieurs, le capital d'ouverture et la remise à niveau
  virtuelle forment le capital de début de cycle.
- Remise à niveau virtuelle : seulement si le mandat signé la prévoit (démo ; le contrat la refuse en réel). Elle
  n'efface ni la performance nette, ni les pertes, ni le budget consommé.
- Réserve : mouvement interne qui ne change pas le solde ; elle sort du dimensionnement.
- Capital de dimensionnement : la formule du Risk Engine (ADR 0021, ``control/risk/sizing.py``), réécrite ici parce
  que les cycles n'importent pas le contrôle ; un test de propriété garantit qu'elles restent identiques.
- Verrou du budget de perte : posé à l'instant de l'état quand le budget est atteint, conservé ensuite, même après un
  redressement (ADR 0028).
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Final
from uuid import UUID

from pydantic import ValidationError

from traderia.core.contracts import LedgerEntry, LedgerEntryKind, Mandate, MandateLedgerState, PositionValuation
from traderia.core.contracts.enums import SizingBase
from traderia.core.contracts.ledger import GENESIS_HASH, PERFORMANCE_KINDS, loss_budget_consumed
from traderia.core.signing import chain_hash
from traderia.cycles.schedule import CycleWindow

ZERO: Final = Decimal("0")
HUNDRED: Final = Decimal("100")
K = LedgerEntryKind


class LedgerViewError(ValueError):
    """Registre illisible pour ce mandat et ce cycle : aucun état n'est rendu (le Risk Engine refuse alors)."""


@dataclass(frozen=True, slots=True, kw_only=True)
class LedgerSnapshot:
    """Faits de marché et de compte à l'instant de l'état, fournis par l'appelant. Aucun n'a de valeur par défaut : un
    oubli compterait comme « rien d'ouvert »."""

    as_of: datetime
    valuations: tuple[PositionValuation, ...]
    open_trades: frozenset[UUID]  # trades dont il reste du volume (``DealBook.open_trades``)
    margin_used: Decimal
    open_risk: Decimal
    trades_today: int
    stop_out_level_pct: Decimal | None = None  # niveau de stop-out rapporté par le compte ; None : rien d'émulé


@dataclass(frozen=True, slots=True)
class LedgerCarry:
    """Ce que les cycles et événements antérieurs laissent : latent reporté, plus haut, objectifs, verrou."""

    unrealized_carried_in: Decimal = ZERO  # latent de fin de la clôture précédente
    peak_performance_equity: Decimal | None = None
    targets_reached_pct: tuple[Decimal, ...] = ()
    loss_budget_exhausted_at: datetime | None = None


def _utc(instant: datetime, what: str) -> None:
    if instant.tzinfo is None or instant.utcoffset() != timedelta(0):
        raise LedgerViewError(f"{what} : instant en UTC à fuseau explicite attendu")


def verify_chain(entries: Sequence[LedgerEntry]) -> None:
    previous = GENESIS_HASH
    for position, entry in enumerate(entries):
        if entry.seq != position or entry.prev_hash != previous or chain_hash(entry) != entry.hash:
            raise LedgerViewError(f"chaîne du registre rompue à la position {position}")
        previous = entry.hash


def _check_register(entries: Sequence[LedgerEntry], mandate: Mandate, as_of: datetime) -> None:
    first = entries[0]
    if first.mandate_id != mandate.mandate_id or first.account_ref not in mandate.account_refs:
        raise LedgerViewError("registre d'un autre mandat ou d'un compte que le mandat ne cite pas")
    if any((e.account_ref, e.mandate_id) != (first.account_ref, first.mandate_id) for e in entries):
        raise LedgerViewError("écritures de plusieurs registres mêlées")
    if len({e.data_origin for e in entries}) != 1:
        raise LedgerViewError("provenances mêlées dans un même registre")
    if any(e.effective_at > as_of for e in entries):
        raise LedgerViewError("écriture postérieure à l'instant de l'état")
    resets = any(e.effective_kind is K.VIRTUAL_RESET for e in entries)
    if resets and not mandate.cycle.virtual_reset_in_demo:
        raise LedgerViewError("remise à niveau virtuelle non prévue par le mandat")


def _sizing_capital(trading_capital: Decimal, mandate: Mandate) -> Decimal:
    """Formule du Risk Engine (``control/risk/sizing.sizing_capital``), à l'identique : voir le test de parité."""
    available = max(trading_capital, ZERO)
    rules, reference = mandate.sizing, mandate.cycle.capital_reference
    if rules.base is SizingBase.CURRENT_CAPITAL:
        return available
    if rules.base is SizingBase.REFERENCE_CAPITAL:
        return min(available, reference)
    return min(available, reference * rules.cap_multiple)


def _trades_with_result(entries: Sequence[LedgerEntry]) -> list[tuple[UUID, Decimal, datetime]]:
    """Trade, résultat net et dernière date de chaque trade qui a au moins une sortie, dans l'ordre de la dernière
    écriture. Une position dont seule la commission d'entrée est payée n'a pas encore de résultat."""
    nets: dict[UUID, tuple[Decimal, datetime, bool]] = {}
    for entry in entries:
        if entry.trade_id is not None and entry.is_performance:
            net, at, has_exit = nets.pop(entry.trade_id, (ZERO, entry.effective_at, False))  # réinséré en fin
            has_exit = has_exit or entry.effective_kind is K.REALIZED_PNL
            nets[entry.trade_id] = (net + entry.amount, max(at, entry.effective_at), has_exit)
    return [(trade, net, at) for trade, (net, at, has_exit) in nets.items() if has_exit]


def _consecutive_losses(entries: Sequence[LedgerEntry], open_trades: frozenset[UUID]) -> int:
    """Trades perdants consécutifs les plus récents (résultat net du trade : réalisé et frais du trade).

    Un trade encore ouvert peut ajouter une perte, jamais interrompre la série : une petite sortie partielle gagnante ne
    dit rien de la fin."""
    count = 0
    for trade, net, _ in reversed(_trades_with_result(entries)):
        if net < ZERO:
            count += 1
        elif trade not in open_trades:
            break
    return count


def last_loss_at(entries: Sequence[LedgerEntry]) -> datetime | None:
    """Date du trade perdant le plus récent, perte partielle comprise ; ``None`` s'il n'y en a aucun."""
    return next((at for _, net, at in reversed(_trades_with_result(entries)) if net < ZERO), None)


@dataclass
class _Totals:
    capital_start: Decimal = ZERO
    realized: Decimal = ZERO
    commissions: Decimal = ZERO
    swaps: Decimal = ZERO
    fees: Decimal = ZERO
    manual: Decimal = ZERO
    reserve: Decimal = ZERO
    net_performance: Decimal = ZERO
    resets: Decimal = ZERO

    def add(self, entry: LedgerEntry, *, in_cycle: bool) -> None:
        kind, amount = entry.effective_kind, entry.amount
        if kind in (K.RESERVE_ALLOCATION, K.RESERVE_RELEASE):
            self.reserve += amount if kind is K.RESERVE_ALLOCATION else -amount
        elif kind in PERFORMANCE_KINDS:
            self.net_performance += amount
            if in_cycle:
                self._performance(kind, amount)
            else:
                self.capital_start += amount
        elif kind in (K.MANUAL_DEPOSIT, K.MANUAL_WITHDRAWAL):
            if in_cycle:
                self.manual += amount
            else:
                self.capital_start += amount
        else:  # capital d'ouverture et remise à niveau virtuelle : capital de début de cycle
            self.capital_start += amount
            if kind is K.VIRTUAL_RESET:
                self.resets += amount

    def _performance(self, kind: LedgerEntryKind, amount: Decimal) -> None:
        if kind is K.REALIZED_PNL:
            self.realized += amount
        elif kind is K.COMMISSION:
            self.commissions += amount
        elif kind is K.SWAP:
            self.swaps += amount
        else:
            self.fees += amount


def _totals(entries: Sequence[LedgerEntry], window: CycleWindow) -> _Totals:
    totals, reached = _Totals(), False
    for entry in entries:
        in_cycle = entry.cycle_id == window.cycle_id
        if reached and not in_cycle:
            raise LedgerViewError("écriture d'un autre cycle après le cycle courant : fenêtre de cycle périmée")
        reached = reached or in_cycle
        totals.add(entry, in_cycle=in_cycle)
    return totals


def ledger_state(
    *,
    entries: Sequence[LedgerEntry],
    mandate: Mandate,
    window: CycleWindow,
    snapshot: LedgerSnapshot,
    carry: LedgerCarry,
) -> MandateLedgerState:
    _utc(snapshot.as_of, "instant de l'état")
    if not entries:
        raise LedgerViewError("registre vide : le capital d'ouverture manque")
    if snapshot.as_of < window.started_at:
        raise LedgerViewError("instant de l'état antérieur au début du cycle")
    verify_chain(entries)
    _check_register(entries, mandate, snapshot.as_of)
    totals = _totals(entries, window)
    unrealized = sum((v.total for v in snapshot.valuations), ZERO)
    reference = mandate.cycle.capital_reference
    balance = totals.capital_start + totals.realized + totals.commissions + totals.swaps + totals.fees + totals.manual
    trading_capital = balance + unrealized - totals.reserve
    performance_equity = reference + totals.net_performance + unrealized
    peak = max(carry.peak_performance_equity or reference, performance_equity, reference)
    total_budget = mandate.loss_budget.total_usd
    consumed = loss_budget_consumed(totals.net_performance, unrealized)
    exhausted_at = carry.loss_budget_exhausted_at
    if exhausted_at is None and total_budget is not None and consumed >= total_budget:
        exhausted_at = snapshot.as_of
    equity = balance + unrealized
    level = snapshot.stop_out_level_pct
    stop_out = level is not None and snapshot.margin_used > ZERO and equity * HUNDRED / snapshot.margin_used <= level
    try:
        return MandateLedgerState(
            account_ref=entries[0].account_ref,
            mandate_id=mandate.mandate_id,
            mandate_version=mandate.version,
            cycle_id=window.cycle_id,
            cycle_kind=mandate.cycle.kind,
            mandate_started_at=entries[0].effective_at,
            cycle_started_at=window.started_at,
            as_of=snapshot.as_of,
            ledger_head_seq=entries[-1].seq,
            capital_reference=reference,
            capital_start=totals.capital_start,
            cycle_realized_pnl=totals.realized,
            cycle_commissions=totals.commissions,
            cycle_swaps=totals.swaps,
            cycle_fees=totals.fees,
            cycle_manual_flows=totals.manual,
            unrealized_carried_in=carry.unrealized_carried_in,
            unrealized_pnl=unrealized,
            reserve=totals.reserve,
            sizing_capital=_sizing_capital(trading_capital, mandate),
            margin_used=snapshot.margin_used,
            open_risk=snapshot.open_risk,
            trades_today=snapshot.trades_today,
            consecutive_losses=_consecutive_losses(entries, snapshot.open_trades),
            targets_reached_pct=carry.targets_reached_pct,
            stop_out_emulated=stop_out,
            mandate_net_performance=totals.net_performance,
            virtual_resets_total=totals.resets,
            peak_performance_equity=peak,
            loss_budget_total=total_budget,
            loss_budget_exhausted_at=exhausted_at,
        )
    except ValidationError as error:
        raise LedgerViewError(f"état du registre incohérent : {error.error_count()} écart(s)") from error
