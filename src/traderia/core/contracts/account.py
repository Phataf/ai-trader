"""État du compte tel que rapporté par MT5, et registre virtuel du mandat (capital de 100 USD)."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated
from uuid import UUID

from pydantic import Field, model_validator

from .base import AccountRef, ContractModel, NonNegativeDecimal, PositiveDecimal, Slug, Symbol, UtcDatetime
from .enums import CycleKind, DataOrigin, Side, TradingMode


class PositionState(ContractModel):
    position_ticket: Annotated[int, Field(gt=0)]
    symbol: Symbol
    side: Side
    volume_lots: PositiveDecimal
    open_price: PositiveDecimal
    stop_loss: PositiveDecimal | None = None  # None = position sans stop : incident critique
    take_profit: PositiveDecimal | None = None
    opened_at: UtcDatetime
    magic: Annotated[int, Field(ge=0)]
    comment: Annotated[str, Field(max_length=64)] = ""
    profit: Decimal
    swap: Decimal


class AccountSnapshot(ContractModel):
    """Photographie du compte. trade_mode_reported vient de MT5 ; la passerelle le compare à la configuration."""

    snapshot_id: UUID
    captured_at: UtcDatetime
    server_time: UtcDatetime
    account_ref: AccountRef
    mode: TradingMode
    trade_mode_reported: TradingMode
    login: Annotated[int, Field(gt=0)]
    server: Annotated[str, Field(min_length=1, max_length=64)]
    currency: Annotated[str, Field(min_length=3, max_length=3)]
    leverage: Annotated[int, Field(gt=0)]
    balance: Decimal
    equity: Decimal
    margin: NonNegativeDecimal
    free_margin: Decimal
    margin_level_pct: Decimal | None = None
    margin_so_call_pct: Decimal | None = None
    margin_so_so_pct: Decimal | None = None
    trade_allowed: bool
    positions: tuple[PositionState, ...] = ()
    data_origin: DataOrigin

    @model_validator(mode="after")
    def _coherence(self) -> AccountSnapshot:
        expected = DataOrigin.XM_REAL if self.mode is TradingMode.REAL else DataOrigin.XM_DEMO
        if self.data_origin is not expected:
            raise ValueError("data_origin incohérent avec le mode")
        return self

    @property
    def mode_mismatch(self) -> bool:
        """Vrai si le compte connecté n'est pas du mode attendu : la passerelle doit tout bloquer."""
        return self.trade_mode_reported is not self.mode


class MandateLedgerState(ContractModel):
    """Capital virtuel du mandat (par exemple 100 USD) tenu par le Risk Engine, indépendant du solde de démo.

    `equity` est la valeur totale ; la réserve (sécurisation, gains conservés) en fait partie mais ne sert pas au
    dimensionnement. `sizing_capital` est le capital sur lequel s'applique le risque par trade, plafonné par le mandat.
    """

    account_ref: AccountRef
    mandate_id: Slug
    cycle_id: Slug
    cycle_kind: CycleKind
    cycle_started_at: UtcDatetime
    as_of: UtcDatetime
    capital_start: PositiveDecimal
    realized_pnl: Decimal
    unrealized_pnl: Decimal
    reserve: NonNegativeDecimal = Decimal("0")
    sizing_capital: NonNegativeDecimal
    margin_used: NonNegativeDecimal
    open_risk: NonNegativeDecimal
    trades_today: Annotated[int, Field(ge=0)]
    consecutive_losses: Annotated[int, Field(ge=0)]
    targets_reached_pct: tuple[PositiveDecimal, ...] = ()
    stop_out_emulated: bool = False

    @property
    def equity(self) -> Decimal:
        return self.capital_start + self.realized_pnl + self.unrealized_pnl

    @property
    def trading_capital(self) -> Decimal:
        return self.equity - self.reserve

    @model_validator(mode="after")
    def _coherence(self) -> MandateLedgerState:
        if self.as_of < self.cycle_started_at:
            raise ValueError("as_of précède le début du cycle")
        if self.sizing_capital > max(self.trading_capital, Decimal("0")):
            raise ValueError("le capital de dimensionnement ne peut dépasser le capital de trading")
        return self
