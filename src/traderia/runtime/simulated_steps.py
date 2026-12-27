"""Pas de la boucle d'une session **simulée** (``LoopSteps``) : chacun appelle sa partie.

Adaptation seulement : aucun seuil, aucun refus propre à ce module. Un échec connu rend ``False`` et se dit ; toute
autre erreur remonte, et la boucle arrête le compte.

- **Reconstruire** : le carnet des sorties d'abord, puis la passerelle.
- **Décider les sorties** : une heure d'ouverture refusée ou un écart du serveur inconnu ne retient aucune autre sortie.
- **Envoyer** (``GuardedSend``) : un journal refusé ou une passerelle fermée pendant l'envoi se dit, sans arrêter le
  compte. La passerelle s'est déjà fermée ou retient les entrées ; sa reconstruction reprendra. Rien n'est renvoyé.
- **Régler les issues inconnues**, puis rouvrir aux entrées si plus rien ne reste au journal.
- **Photographier** : une seule passe chez le courtier donne le compte et ses transactions. Chaque transaction s'écrit
  une fois : les résultats de la session restent en base après la fin du courtier factice.
- **Battre** : le bail d'abord, puis l'état des deux rôles.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Final, Protocol
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from traderia.control_service.exit_recovery import ExitRecovery, RecoveryPhase
from traderia.control_service.loop import DueExit, Intake, QuoteReading, due_closes
from traderia.control_service.outcomes import Refreshed, RefreshResult
from traderia.control_service.ports import BrokerFacts
from traderia.control_service.session_closing import SessionExits
from traderia.core.contracts import AccountSnapshot, DealRecord
from traderia.core.ports import Clock
from traderia.core.provenance import EnvironmentKind
from traderia.mt5.dispatch import Command
from traderia.mt5.fake_broker import FakeBroker
from traderia.mt5.gateway import AccountGateway, GatewayClosedError
from traderia.mt5.simulation_settling import UnknownOutcomes
from traderia.mt5.timestamps import TimestampNormalizer
from traderia.observability.logging import get_logger
from traderia.storage.db.budget import LeaseError
from traderia.storage.db.command_journal import CommandJournalError
from traderia.storage.db.records import RecordConflictError
from traderia.storage.db.service_states import BeatStatus

from .broker import _PROVIDER_ERRORS, _READ_ERRORS, ServerClockProvider
from .entry_sending import SignedEntrySender
from .exit_sending import SignedExitSender
from .exits import ExitPositionsFeed
from .held_positions import HeldPositions
from .simulated_facts import SimulatedIntegrity
from .simulated_snapshot import SimulatedSnapshots, SnapshotStore
from .simulated_stores import Heartbeat, LeasedAccount

_log = get_logger(__name__)

_JOURNAL_ERRORS: Final[tuple[type[Exception], ...]] = (CommandJournalError, GatewayClosedError)
SETTLING_ERRORS: Final[tuple[type[Exception], ...]] = _JOURNAL_ERRORS + _READ_ERRORS + (SQLAlchemyError,)


class GuardedSend:
    def __init__(self, dispatch: Callable[[Command], object], *, account_ref: str) -> None:
        self._dispatch = dispatch
        self._ref = account_ref

    def __call__(self, command: Command) -> object:
        """L'état rendu par le répartiteur ; ``None`` si le journal a manqué pendant l'envoi."""
        try:
            return self._dispatch(command)
        except _JOURNAL_ERRORS as error:
            _log.critical(
                "simulated_steps.sending_interrupted",
                account_ref=self._ref,
                command_id=str(command.command_id),
                error_type=type(error).__name__,
            )
            return None


class Refresher(Protocol):
    def refresh(self, account_ref: str) -> RefreshResult: ...


class FactsReader(Protocol):
    def broker_facts(self, account_ref: str, symbol: str | None, others: frozenset[str]) -> BrokerFacts: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class StepParts:
    account_ref: str
    clock: Clock
    push_quotes: Callable[[], QuoteReading]
    broker: FakeBroker
    normalizer: TimestampNormalizer
    server_clock: ServerClockProvider
    facts: FactsReader
    recovery: ExitRecovery
    feed: ExitPositionsFeed
    exits: SessionExits
    exit_sender: SignedExitSender
    entry_sender: SignedEntrySender
    gateway: AccountGateway
    account: LeasedAccount
    unknown: UnknownOutcomes
    integrity: SimulatedIntegrity
    refresher: Refresher
    store: SnapshotStore
    heartbeats: tuple[Heartbeat, ...]


class SimulatedSteps:
    def __init__(self, parts: StepParts) -> None:
        self._parts = parts
        self._ref = parts.account_ref
        self._account: AccountSnapshot | None = None
        self._held = HeldPositions(parts.normalizer, account_ref=parts.account_ref)
        self._kept: set[int] = set()  # transactions déjà écrites ; un compte de session ne sert qu'une fois
        self._snapshots = SimulatedSnapshots(
            environment=EnvironmentKind.SIMULATION,
            account_ref=parts.account_ref,
            read=lambda: self._account,
            store=parts.store,
        )
        self.register_current = False
        """Le dernier passage a mis le registre à jour : sans cela, sa tête ne dit pas la fin de la session."""
        self.register_missed = False
        """Un passage au moins ne l'a pas fait : les limites touchées de la session sont inconnues."""

    # --- lectures et journal

    def push_quotes(self) -> QuoteReading:
        return self._parts.push_quotes()

    def rebuild(self) -> bool:
        return self._parts.recovery.rebuild() and self._parts.gateway.rebuild()

    def sweep(self) -> bool:
        try:
            self._parts.account.journal.expire_overdue(self._ref, self._parts.clock.now())
        except CommandJournalError as error:
            self._tell("simulated_steps.not_swept", error)
            return False
        return True

    def read_positions(self) -> bool:
        return self._parts.feed.read()

    # --- sorties

    def due_exits(self) -> tuple[DueExit, ...] | None:
        return due_closes(self._parts.recovery, self._ref)

    def decide_exits(self) -> bool:
        try:
            positions = self._parts.broker.positions()
        except _READ_ERRORS as error:
            self._tell("simulated_steps.positions_unread", error)
            return False
        return self._parts.exits.decide(self._held.of(positions), server_offset_seconds=self._server_offset())

    def _server_offset(self) -> int | None:
        """``None`` : écart inconnu. Les règles du mandat disent quoi en faire ; l'arrêt demandé ne le lit pas."""
        try:
            sample = self._parts.server_clock()
        except _PROVIDER_ERRORS as error:
            self._tell("simulated_steps.server_offset_unread", error)
            return None
        return None if sample is None else sample.offset_seconds

    def act_on_exit(self, due: DueExit) -> bool:
        return self._parts.exit_sender.act(due)

    def settle_unknown(self) -> bool:
        try:
            settled = self._parts.unknown.run()
        except SETTLING_ERRORS as error:
            self._tell("simulated_steps.not_settled", error)
            return False
        return self._parts.gateway.open_entries() and settled

    def exits_open(self) -> bool:
        return self._parts.gateway.exits_open

    # --- entrées et registre

    def entries_open(self) -> bool:
        return self._parts.gateway.entries_open and self._parts.recovery.phase(self._ref) is RecoveryPhase.OPEN

    def check_integrity(self) -> bool:
        self._parts.integrity.check()
        found = self._parts.integrity.reading()
        return found is not None and found.allows_new_risk

    def refresh_register(self) -> bool:
        """Le registre, puis les traces dues des intentions : à chaque passage, même sans prix ni nouvelle intention.
        Une trace en retard fait échouer cette étape sans toucher à ``register_current`` ; sa cause est au journal
        (``runtime.entry_proof_not_written``, ``runtime.lost_intents_not_recorded``)."""
        self.register_current = isinstance(self._parts.refresher.refresh(self._ref), Refreshed)
        if not self.register_current:
            self.register_missed = True
        return self._parts.entry_sender.settle() and self.register_current

    def take_intent(self) -> Intake:
        return self._parts.entry_sender.take()

    # --- traces

    def write_snapshot(self) -> bool:
        found = self._parts.facts.broker_facts(self._ref, None, frozenset())
        self._account = found.account
        written = self._snapshots.write()
        return found.deals is not None and self._keep(found.deals) and written

    def _keep(self, deals: Iterable[DealRecord]) -> bool:
        for deal in deals:
            if deal.deal_ticket in self._kept:
                continue
            try:
                self._parts.store.put(deal)
            except (SQLAlchemyError, RecordConflictError) as error:
                self._tell("simulated_steps.deal_not_written", error)
                return False
            self._kept.add(deal.deal_ticket)
        return True

    def beat(self, *, healthy: bool) -> bool:
        try:
            self._parts.account.lease.heartbeat()
        except (LeaseError, SQLAlchemyError) as error:  # bail perdu : le journal refuse déjà toute écriture
            _log.critical("simulated_steps.lease_lost", account_ref=self._ref, error_type=type(error).__name__)
            return False
        status = BeatStatus.RUNNING if healthy else BeatStatus.DEGRADED
        beaten = [heartbeat.beat(status) for heartbeat in self._parts.heartbeats]  # tous, même après un échec
        return all(beaten)

    def unsettled_commands(self) -> tuple[UUID, ...] | None:
        try:
            return tuple(self._parts.account.journal.unsettled(self._ref))
        except CommandJournalError as error:
            self._tell("simulated_steps.unsettled_unread", error)
            return None

    def _tell(self, event: str, error: Exception) -> None:
        _log.error(event, account_ref=self._ref, error_type=type(error).__name__)


__all__ = ["SETTLING_ERRORS", "GuardedSend", "SimulatedSteps", "StepParts"]
