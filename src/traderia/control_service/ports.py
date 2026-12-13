"""Lectures dont le service a besoin, et le registre, seule chose qu'il écrit.

Un fait vaut ``None`` quand sa lecture manque ou a échoué : jamais « vide », et jamais une valeur par défaut.
Chaque fait garde l'heure de **sa** lecture ; son âge se mesure depuis elle, pas depuis la fin de toutes les lectures.

Aucun port ne sait émettre une commande ni envoyer un ordre.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from traderia.control.compliance.assemble import IntentHistory
from traderia.control.risk.assemble import (
    CalendarReading,
    IntegrityReading,
    KillSwitchReading,
    MandateReading,
    MarginReading,
    SymbolMeasures,
    UnsettledEntries,
)
from traderia.core.contracts import (
    AccountSnapshot,
    DealRecord,
    LedgerEntry,
    MandateLedgerState,
    ServerClockSample,
    Side,
    StrategyHorizon,
    SymbolSpec,
    Tick,
    TradeIntent,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class RestingOrder:
    """Ordre en attente chez le courtier. Il peut s'exécuter à tout moment : son risque et sa marge comptent déjà."""

    ticket: int
    symbol: str
    side: Side
    volume_lots: Decimal
    price: Decimal
    stop_loss: Decimal | None
    comment: str


@dataclass(frozen=True, slots=True, kw_only=True)
class RestingOrders:
    """Lus **avant** les positions du compte, dans la même passe."""

    orders: tuple[RestingOrder, ...]
    started_at: datetime  # début de la passe, avant le premier appel au terminal


@dataclass(frozen=True, slots=True, kw_only=True)
class SymbolFacts:
    spec: SymbolSpec | None
    tick: Tick | None
    margins: Mapping[Side, MarginReading] | None


@dataclass(frozen=True, slots=True, kw_only=True)
class BrokerFacts:
    resting: RestingOrders | None
    account: AccountSnapshot | None
    deals: tuple[DealRecord, ...] | None  # tout l'historique du compte, lu après les positions
    symbols: Mapping[str, SymbolFacts] | None  # symbole jugé, et ceux des positions et des ordres en attente
    server_clock: ServerClockSample | None
    other_accounts: tuple[AccountSnapshot, ...] | None


@dataclass(frozen=True, slots=True, kw_only=True)
class ControlFacts:
    mandate: MandateReading | None
    command_owners: Mapping[UUID, str] | None  # mandat de chaque commande signée du compte
    kill_switch: KillSwitchReading | None
    integrity: IntegrityReading | None
    calendar: CalendarReading | None
    measures: Mapping[str, SymbolMeasures] | None
    history: IntentHistory | None


class BrokerFactsPort(Protocol):
    def broker_facts(self, account_ref: str, symbol: str, others: frozenset[str]) -> BrokerFacts:
        """Une seule passe, dans l'ordre : ordres en attente, compte, transactions, symboles, autres comptes."""
        ...


class ControlFactsPort(Protocol):
    def control_facts(self, intent: TradeIntent, symbols: frozenset[str]) -> ControlFacts: ...

    def unsettled_entries(self, account_ref: str, *, as_of: datetime) -> UnsettledEntries | None:
        """Commandes d'entrée signées qui n'avaient pas d'issue à ``as_of``, le début de la lecture du courtier, **ou**
        signées depuis. Une entrée aboutie juste après ce début n'est plus « sans issue », et sa position n'est pas
        encore visible : sans cette date, elle échapperait au compte des risques. Règle et horloges :
        ``traderia.control_service.unsettled``."""
        ...


class HorizonPort(Protocol):
    """À côté de ``StatusJournalPort``, qui ne rend que le statut."""

    def registered_horizon(self, strategy_id: str, version: str) -> StrategyHorizon | None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class RegisterReading:
    entries: tuple[LedgerEntry, ...]
    last_state: MandateLedgerState | None  # porte le plus haut et le verrou du budget de perte


class RegisterConflictError(Exception):
    """La tête du registre a avancé, ou un identifiant existe déjà avec un autre contenu. Rien n'a été écrit."""


class RegisterPort(Protocol):
    """Registre virtuel d'un couple (compte, mandat) : la seule chose que le service écrit."""

    def register(self, account_ref: str, mandate_id: str) -> RegisterReading: ...

    def record(self, entries: Sequence[LedgerEntry], state: MandateLedgerState) -> None:
        """Écrit les écritures et l'état calculé avec elles, **tout ou rien**. Réécrire la même chose ne change rien ;
        toute autre différence lève ``RegisterConflictError``. Clé d'un état : le compte, le mandat et son instant."""
        ...
