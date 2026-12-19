"""Enregistrements d'une simulation : trades exécutés (en monnaie du compte et en R) et sort de chaque intention."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from traderia.core.contracts import OrderType, Side

from .costs import ScenarioCosts
from .feed import DataGap

ExitReason = Literal["STOP", "TARGET", "CLOSE", "PARTIAL_CLOSE", "END_OF_DATA"]
EventKind = Literal[
    "FILLED",
    "PARTIALLY_FILLED",
    "PLACED",
    "EXPIRED",
    "CANCELLED",
    "STOP_MOVED",
    "CLOSE_QUEUED",
    "REFUSED_INVALID",
    "REFUSED_OUTSIDE_WINDOW",
    "REFUSED_MIN_VOLUME",
    "REFUSED_LIQUIDITY",
    "REFUSED_MARGIN",
    "REFUSED_STOPS_LEVEL",
    "REFUSED_STOP_WIDENING",
]


@dataclass(frozen=True, slots=True)
class TradeRecord:
    """Une position fermée, ou la partie fermée d'une position. Montants en devise du compte ; ``price_pnl`` comprend
    déjà le spread et le glissement des exécutions (``spread_cost`` et ``slippage_cost`` les détaillent)."""

    ticket: int
    intent_id: UUID
    symbol: str
    side: Side
    order_type: OrderType
    requested_volume: Decimal
    volume: Decimal
    partial_fill: bool
    opened_at: datetime
    entry_price: Decimal
    initial_stop: Decimal
    take_profit: Decimal | None
    closed_at: datetime
    exit_price: Decimal
    exit_reason: ExitReason
    risk_money: Decimal  # perte au stop initial, hors coûts
    price_pnl: Decimal
    spread_cost: Decimal
    slippage_cost: Decimal
    commission: Decimal  # négatif ou nul
    swap: Decimal  # positif = crédit

    @property
    def net_pnl(self) -> Decimal:
        return self.price_pnl + self.commission + self.swap


@dataclass(frozen=True, slots=True)
class OrderEvent:
    at: datetime
    intent_id: UUID
    kind: EventKind
    symbol: str
    detail: str = ""


@dataclass(frozen=True, slots=True)
class RunOutcome:
    """Issue d'une simulation complète dans un scénario de coûts."""

    scenario: ScenarioCosts
    trades: tuple[TradeRecord, ...]
    events: tuple[OrderEvent, ...]
    gaps: tuple[DataGap, ...]
    initial_balance: Decimal
    final_balance: Decimal
    max_equity_drawdown: Decimal  # perte maximale depuis un sommet de l'équité marquée aux clôtures, monnaie
    max_equity_drawdown_fraction: Decimal
    bars_processed: int
    decisions: int  # appels de la stratégie
    first_decision_at: datetime | None = None
    last_decision_at: datetime | None = None
    counts: dict[str, int] = field(default_factory=dict)
    execution_counts: dict[str, int] = field(default_factory=dict)  # hypothèses du moteur, jamais XM
    limit_counts: dict[str, int] = field(default_factory=dict)  # sort des ordres limite ; vide s'il n'y en a pas
