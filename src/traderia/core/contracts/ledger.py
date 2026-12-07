"""Registre virtuel du mandat en ajout seul, clôtures de cycle et état courant (C3, ADR 0025).

Le registre (``LedgerEntry``) est la seule source : solde, résultats, frais et flux se recalculent en le relisant ;
un cycle financier est une vue sur une plage d'écritures, close par une ``CycleClosure`` qui valorise au marché les
positions encore ouvertes. ``MandateLedgerState`` est la photographie courante que le Risk Engine en tire.

Définitions (montants dans la devise du compte) :

- **performance** : écritures REALIZED_PNL, COMMISSION, SWAP et FEE ; **flux** : OPENING_CAPITAL, VIRTUAL_RESET,
  MANUAL_DEPOSIT, MANUAL_WITHDRAWAL ; les mouvements de réserve sont internes et ne changent pas le solde ;
- **solde** = capital de début de cycle + réalisé + commissions + swaps + frais + flux manuels du cycle ;
- **latent** = valorisation au marché des positions ouvertes, swaps courus compris ; jamais acquis ni retirable ;
- **équité** = solde + latent ; **capital disponible** (de trading) = équité - réserve ; la réserve ne peut provenir
  que du solde réalisé ; **capital de dimensionnement** <= capital disponible, plafonné par le mandat (ADR 0021) ;
- **résultat du cycle** = réalisé + commissions + swaps + frais + latent de fin - latent reporté au début : une
  position à cheval sur deux cycles n'est jamais comptée deux fois ;
- **performance nette cumulée** P = somme des écritures de performance depuis l'ouverture du mandat, tous cycles
  confondus ; ni les flux ni les remises à niveau virtuelles ne la modifient ;
- **perte nette cumulée** = max(0, -P) ;
- **budget de perte consommé** = max(0, -(P + min(0, latent))) : les pertes latentes comptent, les gains latents ne
  compensent rien ;
- **équité de performance** = capital de référence + P + latent (indépendante des flux) ; **drawdown** = plus haut
  historique de l'équité de performance - équité de performance ;
- **risque restant sur positions ouvertes** = ``open_risk`` (perte si tous les stops étaient touchés, coûts estimés
  compris) ; **marge de budget** = budget total - consommé - risque restant.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated, ClassVar, Final
from uuid import UUID

from pydantic import Field, model_validator

from .base import (
    AccountRef,
    ContractModel,
    CurrencyCode,
    FiniteDecimal,
    NonNegativeDecimal,
    PositiveDecimal,
    Sha256Hex,
    ShortText,
    Slug,
    Symbol,
    Ticket,
    UtcDatetime,
)
from .enums import CycleEndReason, CycleKind, DataOrigin, LedgerEntryKind, Side

GENESIS_HASH: Final = "0" * 64

PERFORMANCE_KINDS: Final = frozenset(
    {LedgerEntryKind.REALIZED_PNL, LedgerEntryKind.COMMISSION, LedgerEntryKind.SWAP, LedgerEntryKind.FEE}
)
FLOW_KINDS: Final = frozenset(
    {
        LedgerEntryKind.OPENING_CAPITAL,
        LedgerEntryKind.VIRTUAL_RESET,
        LedgerEntryKind.MANUAL_DEPOSIT,
        LedgerEntryKind.MANUAL_WITHDRAWAL,
    }
)
RESERVE_KINDS: Final = frozenset({LedgerEntryKind.RESERVE_ALLOCATION, LedgerEntryKind.RESERVE_RELEASE})


def cumulative_net_loss(net_performance: Decimal) -> Decimal:
    """Perte nette cumulée depuis l'ouverture du mandat."""
    return max(Decimal("0"), -net_performance)


def loss_budget_consumed(net_performance: Decimal, unrealized: Decimal) -> Decimal:
    """Budget de perte consommé : pertes réalisées nettes et pertes latentes ; les gains latents ne compensent rien."""
    return max(Decimal("0"), -(net_performance + min(Decimal("0"), unrealized)))


LEDGER_ORIGINS: Final = frozenset({DataOrigin.XM_DEMO, DataOrigin.XM_REAL, DataOrigin.SIMULATED})
"""Provenances du registre virtuel (ADR 0034, version 2) : un compte XM, ou une simulation qui le dit."""


class LedgerEntry(ContractModel):
    """Écriture du registre virtuel. ``hash = SHA-256(prev_hash + JSON canonique sans hash)``
    (``traderia.core.signing.chain_hash``) ; une correction est une nouvelle écriture qui cite celle qu'elle rectifie
    et en reprend la famille (``corrected_kind``) : corriger un résultat réalisé modifie la performance et le budget de
    perte, corriger un flux ne les modifie pas."""

    CONTRACT_VERSION: ClassVar[int] = 2  # ADR 0034 : SIMULATED admis en démo ; forme inchangée

    entry_id: UUID
    seq: Annotated[int, Field(ge=0)]
    recorded_at: UtcDatetime
    effective_at: UtcDatetime
    account_ref: AccountRef
    mandate_id: Slug
    mandate_version: Annotated[int, Field(ge=1)]
    cycle_id: Slug
    kind: LedgerEntryKind
    amount: FiniteDecimal
    currency: CurrencyCode
    trade_id: UUID | None = None
    deal_ticket: Ticket | None = None
    corrects_entry_id: UUID | None = None
    corrected_kind: LedgerEntryKind | None = None  # famille de l'écriture corrigée, pour une correction
    note: ShortText = ""
    data_origin: DataOrigin
    prev_hash: Sha256Hex
    hash: Sha256Hex | None = None

    @model_validator(mode="after")
    def _coherence(self) -> LedgerEntry:
        kind, amount = self.kind, self.amount
        if self.data_origin not in LEDGER_ORIGINS:
            raise ValueError("le registre virtuel tient des comptes XM, ou simulés (jamais un historique externe)")
        if self.seq == 0 and (kind is not LedgerEntryKind.OPENING_CAPITAL or self.prev_hash != GENESIS_HASH):
            raise ValueError("la première écriture est le capital d'ouverture, chaînée à l'empreinte initiale")
        if kind is LedgerEntryKind.OPENING_CAPITAL and (self.seq != 0 or amount <= 0):
            raise ValueError("le capital d'ouverture est positif et seulement en première écriture")
        if kind is LedgerEntryKind.MANUAL_DEPOSIT and amount <= 0:
            raise ValueError("un dépôt est positif")
        if kind is LedgerEntryKind.MANUAL_WITHDRAWAL and amount >= 0:
            raise ValueError("un retrait est négatif")
        if kind in RESERVE_KINDS and amount <= 0:
            raise ValueError("un mouvement de réserve s'exprime en montant positif")
        if kind is LedgerEntryKind.VIRTUAL_RESET and self.data_origin is DataOrigin.XM_REAL:
            raise ValueError("une remise à niveau virtuelle n'existe qu'en démo")
        if kind in PERFORMANCE_KINDS and self.deal_ticket is None:
            raise ValueError("une écriture de performance provient d'une transaction du journal")
        manual = kind in (LedgerEntryKind.MANUAL_DEPOSIT, LedgerEntryKind.MANUAL_WITHDRAWAL)
        if manual and self.data_origin is DataOrigin.XM_REAL and self.deal_ticket is None:
            raise ValueError("en réel, un flux manuel provient d'une opération de solde constatée au courtier")
        correction = kind is LedgerEntryKind.CORRECTION
        if correction != (self.corrects_entry_id is not None) or correction != (self.corrected_kind is not None):
            raise ValueError("corrects_entry_id et corrected_kind sont exigés pour une correction et interdits sinon")
        if self.corrected_kind in (LedgerEntryKind.CORRECTION, LedgerEntryKind.OPENING_CAPITAL):
            raise ValueError("une correction vise l'écriture d'origine ; le capital d'ouverture ne se corrige pas")
        if self.effective_at > self.recorded_at:
            raise ValueError("une écriture constate un fait passé : effective_at <= recorded_at")
        return self

    @property
    def effective_kind(self) -> LedgerEntryKind:
        """Famille comptable de l'écriture : celle de l'écriture corrigée pour une correction."""
        return self.corrected_kind if self.corrected_kind is not None else self.kind

    @property
    def is_performance(self) -> bool:
        return self.effective_kind in PERFORMANCE_KINDS

    @property
    def is_flow(self) -> bool:
        return self.effective_kind in FLOW_KINDS


class PositionValuation(ContractModel):
    """Valorisation au marché d'une position à un instant donné (bornes de cycle, rapports)."""

    position_ticket: Ticket
    symbol: Symbol
    side: Side
    volume_lots: PositiveDecimal
    open_price: PositiveDecimal
    mark_price: PositiveDecimal
    unrealized_pnl: FiniteDecimal  # POSITION_PROFIT au prix de marque
    swap_accrued: FiniteDecimal  # POSITION_SWAP, payé ou encaissé à la fermeture
    valued_at: UtcDatetime

    @property
    def total(self) -> Decimal:
        return self.unrealized_pnl + self.swap_accrued


class CycleClosure(ContractModel):
    """Clôture comptable d'un cycle : fige ses comptes, valorise les positions ouvertes, ouvre le suivant. Elle
    n'émet aucun ordre, ne ferme aucune position, ne déplace aucun fonds et ne remet jamais à zéro le budget global
    de perte."""

    closure_id: UUID
    account_ref: AccountRef
    mandate_id: Slug
    mandate_version: Annotated[int, Field(ge=1)]
    cycle_id: Slug
    cycle_kind: CycleKind
    started_at: UtcDatetime
    ended_at: UtcDatetime
    end_reason: CycleEndReason
    first_entry_seq: Annotated[int, Field(ge=0)]
    last_entry_seq: Annotated[int, Field(ge=0)]
    ledger_head_hash: Sha256Hex
    capital_start: FiniteDecimal  # solde au début du cycle, remise à niveau virtuelle éventuelle comprise
    realized_pnl: FiniteDecimal
    commissions: FiniteDecimal
    swaps: FiniteDecimal
    fees: FiniteDecimal
    manual_flows: FiniteDecimal  # dépôts et retraits du propriétaire, jamais de la performance
    balance_end: FiniteDecimal
    unrealized_carried_in: FiniteDecimal  # latent valorisé à la clôture du cycle précédent
    open_positions_end: tuple[PositionValuation, ...] = ()
    unrealized_end: FiniteDecimal
    trading_result: FiniteDecimal
    mandate_net_performance_end: FiniteDecimal  # P à la clôture, tous cycles confondus
    cumulative_net_loss_end: NonNegativeDecimal
    loss_budget_consumed_end: NonNegativeDecimal
    loss_budget_total: PositiveDecimal | None = None
    next_cycle_id: Slug | None = None
    data_origin: DataOrigin

    @model_validator(mode="after")
    def _coherence(self) -> CycleClosure:
        if self.ended_at <= self.started_at:
            raise ValueError("ended_at doit suivre started_at")
        if self.last_entry_seq < self.first_entry_seq:
            raise ValueError("plage d'écritures vide ou inversée")
        performance = self.realized_pnl + self.commissions + self.swaps + self.fees
        if self.balance_end != self.capital_start + performance + self.manual_flows:
            raise ValueError("solde de fin = début + réalisé + commissions + swaps + frais + flux manuels")
        if any(v.valued_at != self.ended_at for v in self.open_positions_end):
            raise ValueError("les positions ouvertes sont valorisées à l'instant de la clôture")
        if self.unrealized_end != sum((v.total for v in self.open_positions_end), Decimal("0")):
            raise ValueError("latent de fin = somme des valorisations")
        if self.trading_result != performance + self.unrealized_end - self.unrealized_carried_in:
            raise ValueError("résultat du cycle = performance réalisée + variation du latent")
        if self.cumulative_net_loss_end != cumulative_net_loss(self.mandate_net_performance_end):
            raise ValueError("perte nette cumulée incohérente")
        consumed = loss_budget_consumed(self.mandate_net_performance_end, self.unrealized_end)
        if self.loss_budget_consumed_end != consumed:
            raise ValueError("budget de perte consommé incohérent")
        if self.end_reason is CycleEndReason.LOSS_BUDGET_EXHAUSTED and (
            self.loss_budget_total is None or consumed < self.loss_budget_total
        ):
            raise ValueError("budget épuisé : le budget total est fixé et atteint")
        return self

    @property
    def equity_end(self) -> Decimal:
        return self.balance_end + self.unrealized_end


class MandateLedgerState(ContractModel):
    """État courant du registre virtuel du mandat (par exemple 100 USD), tenu par le Risk Engine, indépendant du solde
    du compte de démo. Voir les définitions en tête du module."""

    account_ref: AccountRef
    mandate_id: Slug
    mandate_version: Annotated[int, Field(ge=1)]
    cycle_id: Slug
    cycle_kind: CycleKind
    mandate_started_at: UtcDatetime
    cycle_started_at: UtcDatetime
    as_of: UtcDatetime
    ledger_head_seq: Annotated[int, Field(ge=0)]
    capital_reference: PositiveDecimal
    # cycle en cours
    capital_start: FiniteDecimal
    cycle_realized_pnl: FiniteDecimal = Decimal("0")
    cycle_commissions: FiniteDecimal = Decimal("0")
    cycle_swaps: FiniteDecimal = Decimal("0")
    cycle_fees: FiniteDecimal = Decimal("0")
    cycle_manual_flows: FiniteDecimal = Decimal("0")
    unrealized_carried_in: FiniteDecimal = Decimal("0")
    # valorisation et exposition courantes
    unrealized_pnl: FiniteDecimal = Decimal("0")
    reserve: NonNegativeDecimal = Decimal("0")
    sizing_capital: NonNegativeDecimal
    margin_used: NonNegativeDecimal
    open_risk: NonNegativeDecimal
    trades_today: Annotated[int, Field(ge=0)]
    consecutive_losses: Annotated[int, Field(ge=0)]
    targets_reached_pct: tuple[PositiveDecimal, ...] = ()
    stop_out_emulated: bool = False
    # depuis l'ouverture du mandat, jamais remis à zéro par un cycle ni par une remise à niveau virtuelle
    mandate_net_performance: FiniteDecimal = Decimal("0")
    virtual_resets_total: FiniteDecimal = Decimal("0")  # information : somme des remises à niveau en démo
    peak_performance_equity: PositiveDecimal
    loss_budget_total: PositiveDecimal | None = None
    loss_budget_exhausted_at: UtcDatetime | None = None  # verrou : levé seulement par un nouveau mandat signé

    @property
    def cycle_performance_realized(self) -> Decimal:
        return self.cycle_realized_pnl + self.cycle_commissions + self.cycle_swaps + self.cycle_fees

    @property
    def balance(self) -> Decimal:
        return self.capital_start + self.cycle_performance_realized + self.cycle_manual_flows

    @property
    def equity(self) -> Decimal:
        return self.balance + self.unrealized_pnl

    @property
    def trading_capital(self) -> Decimal:
        """Capital disponible : équité hors réserve."""
        return self.equity - self.reserve

    @property
    def cycle_trading_result(self) -> Decimal:
        return self.cycle_performance_realized + self.unrealized_pnl - self.unrealized_carried_in

    @property
    def cumulative_net_loss(self) -> Decimal:
        return cumulative_net_loss(self.mandate_net_performance)

    @property
    def loss_budget_consumed(self) -> Decimal:
        return loss_budget_consumed(self.mandate_net_performance, self.unrealized_pnl)

    @property
    def loss_budget_remaining(self) -> Decimal | None:
        if self.loss_budget_total is None:
            return None
        return self.loss_budget_total - self.loss_budget_consumed

    @property
    def loss_budget_headroom(self) -> Decimal | None:
        """Ce qui reste du budget si tous les stops ouverts étaient touchés."""
        remaining = self.loss_budget_remaining
        return None if remaining is None else remaining - self.open_risk

    @property
    def performance_equity(self) -> Decimal:
        return self.capital_reference + self.mandate_net_performance + self.unrealized_pnl

    @property
    def drawdown(self) -> Decimal:
        return self.peak_performance_equity - self.performance_equity

    @property
    def drawdown_fraction(self) -> Decimal:
        return self.drawdown / self.peak_performance_equity

    @property
    def entries_locked_by_loss_budget(self) -> bool:
        return self.loss_budget_exhausted_at is not None

    @model_validator(mode="after")
    def _coherence(self) -> MandateLedgerState:
        if not self.mandate_started_at <= self.cycle_started_at <= self.as_of:
            raise ValueError("ordre attendu : ouverture du mandat <= début du cycle <= as_of")
        if self.reserve > max(self.balance, Decimal("0")):
            raise ValueError("la réserve ne provient que du solde réalisé : un gain latent n'est jamais acquis")
        if self.sizing_capital > max(self.trading_capital, Decimal("0")):
            raise ValueError("le capital de dimensionnement ne peut dépasser le capital de trading")
        if self.peak_performance_equity < max(self.performance_equity, self.capital_reference):
            raise ValueError("le plus haut de l'équité de performance est au moins l'équité courante et la référence")
        total = self.loss_budget_total
        if total is not None and self.loss_budget_consumed >= total and self.loss_budget_exhausted_at is None:
            raise ValueError("budget de perte atteint : le verrou loss_budget_exhausted_at est obligatoire")
        if self.loss_budget_exhausted_at is not None and self.loss_budget_exhausted_at > self.as_of:
            raise ValueError("verrou du budget postérieur à as_of")
        return self
