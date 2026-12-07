"""État du compte tel que rapporté par MT5 (C5, ADR 0022). Le registre virtuel du mandat est dans ``ledger``."""

from __future__ import annotations

from typing import Annotated, ClassVar, Final
from uuid import UUID

from pydantic import Field, model_validator

from ..safety import REAL_TRADING_AVAILABLE
from .base import (
    AccountRef,
    ContractModel,
    CurrencyCode,
    FiniteDecimal,
    Login,
    NonNegativeDecimal,
    PositiveDecimal,
    ServerName,
    Symbol,
    Ticket,
    UtcDatetime,
)
from .enums import DataOrigin, MarginMode, ReportedTradeMode, Side, TradingMode, execution_origin_allowed

TRADE_MODE_BY_RAW: Final = {0: ReportedTradeMode.DEMO, 1: ReportedTradeMode.CONTEST, 2: ReportedTradeMode.REAL}
"""``ACCOUNT_TRADE_MODE`` de MT5 : 0 démo, 1 concours, 2 réel. Toute autre valeur : UNKNOWN."""
MARGIN_MODE_BY_RAW: Final = {0: MarginMode.RETAIL_NETTING, 1: MarginMode.EXCHANGE, 2: MarginMode.RETAIL_HEDGING}
"""``ACCOUNT_MARGIN_MODE`` de MT5. Toute autre valeur : UNKNOWN."""
ALLOWED_MARGIN_MODES: Final = frozenset({MarginMode.RETAIL_HEDGING})
"""Hypothèse H-ACC-01 (``docs/runbook/xm-facts.md``) : les comptes MT5 de XM sont en couverture. La passerelle
raisonne par ticket de position ; un compte en compensation changerait la sémantique des fermetures : refusé."""


class PositionState(ContractModel):
    position_ticket: Ticket
    symbol: Symbol
    side: Side
    volume_lots: PositiveDecimal
    open_price: PositiveDecimal
    stop_loss: PositiveDecimal | None = None  # None = position sans stop : incident critique
    take_profit: PositiveDecimal | None = None
    opened_at: UtcDatetime
    magic: Annotated[int, Field(ge=0)]
    comment: Annotated[str, Field(max_length=64)] = ""
    profit: FiniteDecimal
    swap: FiniteDecimal


class AccountSnapshot(ContractModel):
    """Photographie du compte et du terminal. La passerelle refuse tout ordre tant que ``blocking_reasons`` n'est pas
    vide ; le connecteur refuse de démarrer si le mode rapporté diffère du mode configuré."""

    CONTRACT_VERSION: ClassVar[int] = 2  # ADR 0034 : SIMULATED admis en démo ; forme inchangée

    snapshot_id: UUID
    captured_at: UtcDatetime
    server_time: UtcDatetime
    account_ref: AccountRef
    mode: TradingMode  # mode configuré pour ce compte
    trade_mode_raw: Annotated[int, Field(ge=0)]  # ACCOUNT_TRADE_MODE brut
    trade_mode_reported: ReportedTradeMode
    margin_mode_raw: Annotated[int, Field(ge=0)]  # ACCOUNT_MARGIN_MODE brut
    margin_mode: MarginMode
    login: Login
    server: ServerName
    currency: CurrencyCode
    leverage: Annotated[int, Field(gt=0)]
    balance: FiniteDecimal
    equity: FiniteDecimal
    margin: NonNegativeDecimal
    free_margin: FiniteDecimal
    margin_level_pct: FiniteDecimal | None = None
    margin_so_call_pct: FiniteDecimal | None = None
    margin_so_so_pct: FiniteDecimal | None = None
    trade_allowed: bool  # ACCOUNT_TRADE_ALLOWED : le compte accepte des ordres
    trade_expert: bool  # ACCOUNT_TRADE_EXPERT : le compte accepte les ordres d'un programme
    terminal_trade_allowed: bool  # terminal_info().trade_allowed : bouton « Algo Trading » du terminal
    terminal_connected: bool
    positions: tuple[PositionState, ...] = ()
    data_origin: DataOrigin

    @model_validator(mode="after")
    def _coherence(self) -> AccountSnapshot:
        if not execution_origin_allowed(self.mode, self.data_origin):
            raise ValueError("data_origin incohérent avec le mode (démo : XM_DEMO ou SIMULATED ; réel : XM_REAL)")
        if TRADE_MODE_BY_RAW.get(self.trade_mode_raw, ReportedTradeMode.UNKNOWN) is not self.trade_mode_reported:
            raise ValueError("trade_mode_reported ne correspond pas au mode brut")
        if MARGIN_MODE_BY_RAW.get(self.margin_mode_raw, MarginMode.UNKNOWN) is not self.margin_mode:
            raise ValueError("margin_mode ne correspond pas au mode brut")
        return self

    @property
    def hedging(self) -> bool:
        """Couverture (plusieurs positions par symbole) ; faux en compensation ou en mode inconnu."""
        return self.margin_mode is MarginMode.RETAIL_HEDGING

    @property
    def mode_mismatch(self) -> bool:
        """Vrai si le compte connecté n'est pas du mode attendu (CONTEST et UNKNOWN ne correspondent à aucun mode)."""
        return self.trade_mode_reported.value != self.mode.value

    @property
    def blocking_reasons(self) -> tuple[str, ...]:
        """Raisons de refuser tout nouvel ordre. Vide seulement si le compte et le terminal sont dans un état permis."""
        reasons: list[str] = []
        if self.trade_mode_reported is ReportedTradeMode.CONTEST:
            reasons.append("ACCOUNT_CONTEST_REFUSED")
        if self.trade_mode_reported is ReportedTradeMode.UNKNOWN:
            reasons.append("ACCOUNT_MODE_UNKNOWN")
        if self.mode_mismatch:
            reasons.append("ACCOUNT_MODE_MISMATCH")
        if not REAL_TRADING_AVAILABLE and (
            self.mode is TradingMode.REAL or self.trade_mode_reported is ReportedTradeMode.REAL
        ):
            reasons.append("REAL_TRADING_LOCKED")
        if self.margin_mode not in ALLOWED_MARGIN_MODES:
            reasons.append("MARGIN_MODE_NOT_ALLOWED")
        if not self.trade_allowed:
            reasons.append("ACCOUNT_TRADE_DISABLED")
        if not self.trade_expert:
            reasons.append("ACCOUNT_EXPERT_TRADING_DISABLED")
        if not self.terminal_trade_allowed:
            reasons.append("TERMINAL_ALGO_TRADING_DISABLED")
        if not self.terminal_connected:
            reasons.append("TERMINAL_DISCONNECTED")
        return tuple(reasons)

    @property
    def positions_without_stop(self) -> tuple[PositionState, ...]:
        return tuple(p for p in self.positions if p.stop_loss is None)
