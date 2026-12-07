"""Journal des transactions (C2, ADR 0022) : ce qui s'est réellement passé au courtier.

- ``DealRecord`` : une transaction MT5 (``history_deals_get``), écrite en ajout seul par la passerelle, quelle qu'en
  soit l'origine (commande signée, gardien, stop, objectif, stop-out, swap, opération manuelle du propriétaire).
- ``TradeRecord`` : une position reconstituée à partir de ses transactions (ouverture, exécutions partielles,
  fermetures), avec son résultat brut, ses commissions, swaps et frais, son résultat net et son résultat en R.
  Une révision ne modifie jamais la précédente : elle porte un numéro supérieur.

Ce journal est la source de la comptabilité (``LedgerEntry``), du laboratoire (vues en lecture seule) et de la porte
statistique (``QualificationCertificate.evidence_sha256``). Ni l'agent ni le laboratoire ne peuvent l'écrire.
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
    Login,
    Magic,
    NonNegativeDecimal,
    PositiveDecimal,
    ServerName,
    Sha256Hex,
    Slug,
    Symbol,
    Ticket,
    UtcDatetime,
    Version,
)
from .enums import (
    Approach,
    DataOrigin,
    DealEntry,
    DealKind,
    DealReason,
    ExecutionOrigin,
    Side,
    TradeStatus,
    TradingMode,
    execution_origin_allowed,
)

R_MULTIPLE_QUANTUM: Final = Decimal("0.0001")
"""Précision du résultat en R : net / risque initial, arrondi au plus proche à 4 décimales."""


class DealRecord(ContractModel):
    """Transaction MT5 telle que le courtier l'a enregistrée. Les montants sont dans la devise du compte."""

    CONTRACT_VERSION: ClassVar[int] = 2  # ADR 0034 : SIMULATED admis en démo ; forme inchangée

    record_id: UUID
    recorded_at: UtcDatetime
    account_ref: AccountRef
    mode: TradingMode
    login: Login
    server: ServerName
    deal_ticket: Ticket
    order_ticket: Ticket | None = None
    position_ticket: Ticket | None = None  # DEAL_POSITION_ID
    kind: DealKind
    kind_raw: Annotated[int, Field(ge=0)]  # DEAL_TYPE brut, conservé pour l'audit
    entry: DealEntry
    reason: DealReason
    reason_raw: Annotated[int, Field(ge=0)]
    origin: ExecutionOrigin
    command_id: UUID | None = None  # retrouvé par le commentaire tia:<12> quand la passerelle est l'auteur
    magic: Magic = 0
    comment: Annotated[str, Field(max_length=64)] = ""
    symbol: Symbol | None = None
    side: Side | None = None
    volume_lots: NonNegativeDecimal = Decimal("0")
    price: NonNegativeDecimal = Decimal("0")
    profit: FiniteDecimal = Decimal("0")  # résultat brut (DEAL_PROFIT)
    commission: FiniteDecimal = Decimal("0")
    swap: FiniteDecimal = Decimal("0")
    fee: FiniteDecimal = Decimal("0")
    currency: CurrencyCode
    executed_at: UtcDatetime  # converti avec le décalage mesuré du serveur
    time_msc: Annotated[int, Field(gt=0)]  # heure du serveur brute, millisecondes
    data_origin: DataOrigin

    @model_validator(mode="after")
    def _coherence(self) -> DealRecord:
        if not execution_origin_allowed(self.mode, self.data_origin):
            raise ValueError("data_origin incohérent avec le mode (démo : XM_DEMO ou SIMULATED ; réel : XM_REAL)")
        if self.kind is DealKind.TRADE:
            if self.symbol is None or self.side is None or self.position_ticket is None:
                raise ValueError("une transaction de trading précise symbole, côté et position")
            if self.volume_lots <= 0 or self.price <= 0:
                raise ValueError("une transaction de trading précise un volume et un prix positifs")
            if self.entry is DealEntry.NONE:
                raise ValueError("une transaction de trading entre ou sort d'une position")
        elif self.entry is not DealEntry.NONE or self.volume_lots != 0:
            raise ValueError("une opération hors trading ne porte ni position ni volume")
        if self.origin is ExecutionOrigin.GATEWAY and self.command_id is None:
            raise ValueError("une transaction de la passerelle se rattache à sa commande")
        return self

    @property
    def net_amount(self) -> Decimal:
        return self.profit + self.commission + self.swap + self.fee

    @property
    def is_performance(self) -> bool:
        """Vrai pour une transaction de trading. Dépôts, retraits, crédits et bonus ne sont jamais de la performance."""
        return self.kind is DealKind.TRADE


class TradeRecord(ContractModel):
    """Position reconstituée depuis ses transactions. Le résultat en R rapporte le net au risque initial, mesuré à
    l'ouverture entre le prix d'entrée et le stop initial, dans la devise du compte."""

    CONTRACT_VERSION: ClassVar[int] = 2  # ADR 0034 : SIMULATED admis en démo ; forme inchangée

    trade_id: UUID
    revision: Annotated[int, Field(ge=1)]  # une correction crée une révision, jamais une modification en place
    recorded_at: UtcDatetime
    account_ref: AccountRef
    mode: TradingMode
    mandate_id: Slug
    mandate_version: Annotated[int, Field(ge=1)]
    approach: Approach
    strategy_id: Slug
    strategy_version: Version
    strategy_artifact_sha256: Sha256Hex
    position_ticket: Ticket
    open_command_id: UUID | None = None  # None : position ouverte hors de la passerelle (incident)
    symbol: Symbol
    side: Side
    status: TradeStatus
    opened_at: UtcDatetime
    closed_at: UtcDatetime | None = None
    entry_volume_lots: PositiveDecimal
    closed_volume_lots: NonNegativeDecimal = Decimal("0")
    avg_entry_price: PositiveDecimal
    avg_exit_price: PositiveDecimal | None = None
    initial_stop_loss: PositiveDecimal
    initial_risk_amount: PositiveDecimal
    gross_profit: FiniteDecimal = Decimal("0")
    commission: FiniteDecimal = Decimal("0")
    swap: FiniteDecimal = Decimal("0")
    fee: FiniteDecimal = Decimal("0")
    net_profit: FiniteDecimal = Decimal("0")
    r_multiple: FiniteDecimal | None = None
    close_origins: tuple[ExecutionOrigin, ...] = ()
    deal_tickets: Annotated[tuple[Ticket, ...], Field(min_length=1)]
    data_origin: DataOrigin

    @model_validator(mode="after")
    def _coherence(self) -> TradeRecord:
        if not execution_origin_allowed(self.mode, self.data_origin):
            raise ValueError("data_origin incohérent avec le mode (démo : XM_DEMO ou SIMULATED ; réel : XM_REAL)")
        if len(set(self.deal_tickets)) != len(self.deal_tickets):
            raise ValueError("transaction citée deux fois")
        if self.net_profit != self.gross_profit + self.commission + self.swap + self.fee:
            raise ValueError("net = brut + commissions + swaps + frais")
        if self.closed_volume_lots > self.entry_volume_lots:
            raise ValueError("volume fermé supérieur au volume ouvert")
        stop_ok = (
            self.initial_stop_loss < self.avg_entry_price
            if self.side is Side.BUY
            else self.initial_stop_loss > self.avg_entry_price
        )
        if not stop_ok:
            raise ValueError("stop initial du mauvais côté du prix d'entrée")
        if self.status is TradeStatus.CLOSED:
            if self.closed_at is None or self.avg_exit_price is None or self.r_multiple is None:
                raise ValueError("un trade clos précise sa date, son prix de sortie et son résultat en R")
            if self.closed_volume_lots != self.entry_volume_lots:
                raise ValueError("un trade clos a fermé tout son volume")
            if self.closed_at < self.opened_at:
                raise ValueError("fermeture antérieure à l'ouverture")
            if not self.close_origins:
                raise ValueError("un trade clos cite l'origine de ses fermetures")
            expected_r = (self.net_profit / self.initial_risk_amount).quantize(R_MULTIPLE_QUANTUM)
            if self.r_multiple != expected_r:
                raise ValueError("r_multiple = net / risque initial, à 4 décimales")
        elif self.closed_at is not None or self.r_multiple is not None:
            raise ValueError("un trade ouvert n'a ni date de fermeture ni résultat en R")
        return self
