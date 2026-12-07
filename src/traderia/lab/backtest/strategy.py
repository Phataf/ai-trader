"""Interface d'une stratégie de backtest : elle lit une vue arrêtée à l'instant et rend des intentions.

« Même interface que le contrôle » (plan 2.3, condition 1) : les ouvertures sont des ``TradeIntent`` et les gestions
des ``ManagementIntent``, contrats du noyau, avec ``mode = DEMO`` et ``data_origin = SIMULATED`` (exécution simulée,
ADR 0034 § 4 précisée). Aucune taille : le dimensionnement est une modélisation propre au laboratoire, jamais une
décision du Risk Engine. Ces intentions restent en mémoire : jamais écrites dans une base opérationnelle.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Final, Protocol
from uuid import UUID

from traderia.core.contracts import ManagementIntent, OrderType, Side, StrategyRef, TradeIntent
from traderia.core.contracts.market import Timeframe

from .feed import MarketView

BACKTEST_ACCOUNT: Final = "sim-backtest"
"""``account_ref`` de toute intention de backtest : jamais un compte."""

Action = TradeIntent | ManagementIntent


@dataclass(frozen=True, slots=True)
class PositionView:
    ticket: int
    intent_id: UUID
    symbol: str
    side: Side
    volume: Decimal
    entry_price: Decimal
    stop_loss: Decimal
    take_profit: Decimal | None
    opened_at: datetime


@dataclass(frozen=True, slots=True)
class PendingView:
    ticket: int
    intent_id: UUID
    symbol: str
    side: Side
    order_type: OrderType
    entry_price: Decimal
    stop_loss: Decimal
    take_profit: Decimal | None
    pending_expires_at: datetime


@dataclass(frozen=True, slots=True)
class BookView:
    """Positions et ordres en attente de la stratégie à l'instant courant (lecture seule)."""

    positions: tuple[PositionView, ...] = ()
    pending: tuple[PendingView, ...] = ()
    queued_intents: tuple[UUID, ...] = ()  # intentions au marché en attente de la prochaine barre

    def has_exposure(self, symbol: str) -> bool:
        return any(p.symbol == symbol for p in self.positions) or any(o.symbol == symbol for o in self.pending)


class BacktestStrategy(Protocol):
    """Stratégie déterministe pour une graine donnée : mêmes vues, même livre, même graine = mêmes intentions."""

    @property
    def ref(self) -> StrategyRef: ...

    @property
    def timeframes(self) -> tuple[Timeframe, ...]:
        """Unités de temps lues en plus de l'unité d'exécution (agrégées par le moteur)."""
        ...

    def on_bar(self, view: MarketView, book: BookView) -> Sequence[Action]:
        """Appelée à chaque clôture de barre de l'unité d'exécution ; ``view.now`` est cet instant."""
        ...


StrategyFactory = Callable[[int], BacktestStrategy]
"""Fabrique d'une stratégie neuve à partir de la graine de l'expérience (une instance par scénario de coûts)."""
