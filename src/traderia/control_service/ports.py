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

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from traderia.control.compliance.assemble import IntentHistory
from traderia.control.risk.assemble import (
    CalendarReading,
    ExitsDue,
    IntegrityReading,
    KillSwitchReading,
    MandateReading,
    MarginReading,
    SymbolMeasures,
    UnsettledEntries,
)
from traderia.control.simulation import SimulationStatus
from traderia.core.contracts import (
    AccountSnapshot,
    DealRecord,
    LedgerEntry,
    Mandate,
    MandateLedgerState,
    ServerClockSample,
    Side,
    StrategyHorizon,
    SymbolSpec,
    Tick,
    TradeIntent,
)
from traderia.core.status_journal import VerifiedStatus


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


@dataclass(frozen=True, slots=True, kw_only=True)
class RegisterFacts:
    """Ce que demande la mise à jour du registre, sans aucune intention.

    ``mandate`` est le **dernier mandat signé** du compte ayant pris effet, **même expiré**
    (``traderia.control_service.mandate_facts.register_mandate``) : les positions ouvertes restent comptées contre lui
    après son échéance (décision MANDAT-EXPIRÉ). ``mandate_expired`` le signale. Ce n'est jamais le mandat du
    jugement : ``ControlFacts.mandate`` ne porte que le mandat en vigueur, et une entrée sous un mandat expiré reste
    refusée. ``None`` : aucun mandat n'a encore pris effet, ou la lecture a échoué."""

    mandate: Mandate | None  # dernier signé, même expiré
    command_owners: Mapping[UUID, str] | None
    measures: Mapping[str, SymbolMeasures] | None
    mandate_expired: bool  # obligatoire : un adaptateur qui l'oublie échoue, jamais « non expiré »


class BrokerFactsPort(Protocol):
    def broker_facts(self, account_ref: str, symbol: str | None, others: frozenset[str]) -> BrokerFacts:
        """Une seule passe, dans l'ordre : ordres en attente, compte, transactions, symboles, autres comptes.
        ``symbol=None`` : aucun symbole jugé, seulement ceux des positions et des ordres en attente."""
        ...


class ControlFactsPort(Protocol):
    def control_facts(self, intent: TradeIntent, symbols: frozenset[str]) -> ControlFacts: ...

    def unsettled_entries(self, account_ref: str, *, as_of: datetime) -> UnsettledEntries | None:
        """Commandes d'entrée signées qui n'avaient pas d'issue à ``as_of``, le début de la lecture du courtier, **ou**
        signées depuis. Une entrée aboutie juste après ce début n'est plus « sans issue », et sa position n'est pas
        encore visible : sans cette date, elle échapperait au compte des risques. Règle et horloges :
        ``traderia.control_service.unsettled``."""
        ...

    def exits_due(self, account_ref: str, *, as_of: datetime) -> ExitsDue | None:
        """Positions du compte dont une sortie décidée n'était pas finie à ``as_of``, le début de la lecture du
        courtier, **ou** s'est finie depuis (173-Q3 : aucune nouvelle entrée tant qu'une sortie reste due). Une sortie
        finie juste après ce début pouvait laisser sa position dans les positions lues. ``None`` si le suivi des
        sorties n'a pas pu être lu : jamais « aucune sortie due ». Tant que le journal des sorties du 1.7.3 n'existe
        pas, aucun adaptateur ne la fournit, et l'absence refuse toute entrée (``READ_FAILED``). Règle :
        ``traderia.control.exits.exits_due``."""
        ...


class RegisterFactsPort(Protocol):
    def register_facts(self, account_ref: str, symbols: frozenset[str]) -> RegisterFacts: ...


class StrategyStatusPort(Protocol):
    """Le journal vérifié du laboratoire (``StatusJournalPort``) ou, sous la portée de simulation seulement, la
    déclaration du service simulé."""

    def verified_status(
        self, strategy_id: str, version: str, public_keys: Mapping[str, Ed25519PublicKey]
    ) -> VerifiedStatus | SimulationStatus | None: ...


class HorizonPort(Protocol):
    """À côté de ``StatusJournalPort``, qui ne rend que le statut."""

    def registered_horizon(self, strategy_id: str, version: str) -> StrategyHorizon | None: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class RegisterReading:
    entries: tuple[LedgerEntry, ...]
    last_state: MandateLedgerState | None  # porte le plus haut et le verrou du budget de perte


class RegisterConflictError(Exception):
    """Le registre a changé depuis sa lecture, ou un identifiant existe déjà avec un autre contenu. Rien n'a été
    écrit."""


class RegisterPort(Protocol):
    """Registre virtuel d'un couple (compte, mandat) : la seule chose que le service écrit."""

    def register(self, account_ref: str, mandate_id: str) -> RegisterReading: ...

    def record(self, entries: Sequence[LedgerEntry], state: MandateLedgerState, *, after: datetime | None) -> None:
        """Écrit les écritures et l'état calculé avec elles, **tout ou rien**. Réécrire la même chose ne change rien ;
        toute autre différence lève ``RegisterConflictError``. Clé d'un état : le compte, le mandat et son instant.

        ``after`` : instant du dernier état lu. S'il n'est plus le dernier, c'est un conflit : un état calculé sans
        connaître le précédent pourrait cacher le verrou de perte qu'il porte. L'attente d'un verrou de la base est
        bornée et courte ; à son terme, l'écriture échoue."""
        ...


class OpeningRegisterPort(RegisterPort, Protocol):
    """À part de ``RegisterPort`` : seule l'ouverture regarde les registres des autres mandats."""

    def mandates(self, account_ref: str) -> frozenset[str]:
        """Mandats qui ont un registre pour ce compte, écriture ou état."""
        ...
