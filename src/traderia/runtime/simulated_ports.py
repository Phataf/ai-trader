"""Début et fin d'une session **simulée**, sur la base : ``StartPort`` et ``RunPort`` (ADR 0044).

Adaptation seulement : ce qui autorise un début, et ce qu'est une fin, vit dans ``control_service``.

**Début.** Toute lecture impossible lève : le démarrage se refuse et rend ce qu'il a pris. Une session sans registre ou
sans photographie n'a pas de fait en base : elle est absente de ``recorded``, donc constatée.

**Fin.** Une lecture impossible rend ``None``, jamais « rien ». Deux désaccords valent aussi ``None`` :

- le registre n'a pas été mis à jour au dernier passage : sa tête ne dit pas encore la dernière fermeture ;
- la dernière photographie en base n'a pas le nombre de positions du courtier : le démarrage suivant lira la base.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Protocol

from sqlalchemy.exc import SQLAlchemyError

from traderia.config.accounts import SimulatedAccountConfig
from traderia.control.registry import RegistryEntry
from traderia.control.stop_request import StopRequest
from traderia.control_service.session_closing import SessionExits
from traderia.control_service.simulated_limits import LimitsUnknownError, limits_touched
from traderia.control_service.simulated_run import Remaining
from traderia.control_service.simulated_session import (
    BaseFacts,
    EmergencyStop,
    SessionEnd,
    SessionJournal,
    SignedMandate,
    limits_of_register,
    read_sessions,
)
from traderia.control_service.simulated_start import SessionBusyError, StartFacts
from traderia.core.contracts import Mandate
from traderia.core.ports import Clock
from traderia.mt5.dispatch import TRANSITIONS
from traderia.mt5.fake_broker import FakeBroker
from traderia.observability.logging import get_logger
from traderia.storage.db.command_journal import CommandJournalError, CommandState
from traderia.storage.db.records import RecordIntegrityError
from traderia.storage.db.simulation_lock import SimulationLockHeldError

from .broker import _READ_ERRORS
from .simulated_stores import LeasedAccount, SimulatedStores

_log = get_logger(__name__)

_UNREAD: Final[tuple[type[Exception], ...]] = (
    CommandJournalError,
    RecordIntegrityError,
    SQLAlchemyError,
    OSError,
    *_READ_ERRORS,
)


def unfinished(states: Iterable[CommandState]) -> int:
    """Commandes qui peuvent encore changer d'état. « Définitif » a une seule définition, celle de la passerelle."""
    return sum(state.status in TRANSITIONS for state in states)


def _signed(entry: RegistryEntry[Mandate] | None) -> SignedMandate | None:
    if entry is None:
        return None
    return SignedMandate(mandate=entry.document, signed_at=entry.signed_at, received_at=entry.received_at)


class SimulatedStart:
    """``StartPort``. ``account`` donne l'identité fictive d'un nom de session ; ``stops`` lit l'arrêt d'urgence de la
    simulation, ``None`` s'il est absent ou illisible ; ``directory`` porte les demandes d'arrêt."""

    def __init__(
        self,
        stores: SimulatedStores,
        *,
        account: Callable[[str], SimulatedAccountConfig],
        stops: Callable[[str], tuple[EmergencyStop, ...] | None],
        directory: Path,
    ) -> None:
        self._stores = stores
        self._account = account
        self._stops = stops
        self._directory = directory
        self._journal = SessionJournal(stores.audit)
        self._leased: dict[str, LeasedAccount] = {}

    def take_lock(self) -> None:
        try:
            self._stores.lock.take()
        except SimulationLockHeldError as held:
            raise SessionBusyError(str(held)) from held

    def release_lock(self) -> None:
        self._stores.lock.release()

    def facts(self, account_ref: str | None) -> StartFacts:
        records = self._stores.records
        sessions = read_sessions(self._stores.audit.events())
        found = {item.account_ref: self._recorded(item.account_ref) for item in sessions}
        recorded = {ref: facts for ref, facts in found.items() if facts is not None}
        commanded = records.accounts_with_commands()
        if account_ref is None:  # constat seul : ni mandat, ni arrêt, ni numéro à juger
            return StartFacts(
                sessions=sessions,
                recorded=recorded,
                stops=None,
                mandate=None,
                accounts_with_commands=commanded,
                names_of_number=frozenset(),
                stop_asked=False,
            )
        identity = self._account(account_ref)
        return StartFacts(
            sessions=sessions,
            recorded=recorded,
            stops=self._stops(account_ref),
            mandate=_signed(self._stores.mandates.latest(account_ref)),
            accounts_with_commands=commanded,
            names_of_number=records.names_of_number(identity.login, identity.server),
            stop_asked=StopRequest(self._directory, account_ref).asked(),
        )

    def _recorded(self, account_ref: str) -> BaseFacts | None:
        state = self._stores.records.last_state(account_ref)
        snapshot = self._stores.records.last_snapshot(account_ref)
        if state is None or snapshot is None:
            return None
        return BaseFacts(
            ledger_seq=state.ledger_head_seq,
            open_positions=len(snapshot.positions),
            unsettled_commands=unfinished(self._stores.commands.commands(account_ref)),
        )

    def take_lease(self, account_ref: str) -> None:
        account = self._stores.open_account(account_ref)
        account.lease.acquire()
        self._leased[account_ref] = account

    def release_lease(self, account_ref: str) -> None:
        self._leased.pop(account_ref).lease.release()

    def leased(self, account_ref: str) -> LeasedAccount:
        return self._leased[account_ref]

    def record_started(self, account_ref: str, *, key_id: str) -> None:
        self._journal.started(account_ref, key_id=key_id)

    def record_end(self, account_ref: str, finished: SessionEnd) -> None:
        self._journal.ended(account_ref, finished)


class RegisterFreshness(Protocol):
    register_current: bool
    register_missed: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class SimulatedRun:
    """``RunPort``. ``mandate`` rend le dernier mandat signé du compte, même expiré."""

    account_ref: str
    stores: SimulatedStores
    broker: FakeBroker
    exits: SessionExits
    steps: RegisterFreshness
    mandate: Callable[[], Mandate | None]
    clock: Clock

    def holds_lock(self) -> bool:
        return self.stores.lock.held()

    def close_everything(self) -> tuple[int, ...]:
        self.exits.close_everything()
        return self._read("positions", lambda: tuple(p.ticket for p in self.broker.positions())) or ()

    def record_stop_requested(self, positions: tuple[int, ...]) -> None:
        SessionJournal(self.stores.audit).stop_requested(self.account_ref, positions=positions)

    def remaining(self) -> Remaining:
        state = self._read("register", lambda: self.stores.records.last_state(self.account_ref))
        return Remaining(
            ledger_seq=None if state is None or not self.steps.register_current else state.ledger_head_seq,
            open_positions=self._read("positions", self._positions),
            resting_orders=self._read("orders", lambda: len(self.broker.open_orders())),
            unsettled_commands=self._read(
                "commands", lambda: unfinished(self.stores.commands.commands(self.account_ref))
            ),
        )

    def _positions(self) -> int | None:
        live = len(self.broker.positions())
        snapshot = self.stores.records.last_snapshot(self.account_ref)
        return live if snapshot is not None and len(snapshot.positions) == live else None

    def register_limits(self) -> tuple[str, ...] | None:
        return self._read("limits", self._limits)

    def _limits(self) -> tuple[str, ...] | None:
        mandate, state = self.mandate(), self.stores.records.last_state(self.account_ref)
        if mandate is None or state is None:
            return None
        entries, _ = self.stores.register.read(self.account_ref, mandate.mandate_id)
        return limits_of_register(ledger=state, mandate=mandate, entries=entries, now=self.clock.now())

    def limits_touched(self) -> tuple[str, ...]:
        if self.steps.register_missed:
            raise LimitsUnknownError("un passage n'a pas mis le registre à jour")
        ref, stores = self.account_ref, self.stores  # le mandat d'une session porte le nom de son compte
        entries, _ = stores.register.read(ref, ref)
        return limits_touched(
            mandates={entry.version: entry.document for entry in stores.mandates.entries() if entry.doc_id == ref},
            states=stores.records.register_states(ref, ref),
            entries=entries,
            deals=stores.records.transactions(ref),
            owners=stores.register.command_owners(ref),
        )

    def record_end(self, finished: SessionEnd) -> None:
        SessionJournal(self.stores.audit).ended(self.account_ref, finished)

    def _read[T](self, what: str, reading: Callable[[], T | None]) -> T | None:
        try:
            return reading()
        except _UNREAD as error:
            _log.warning(
                "simulated_run.unread", account_ref=self.account_ref, what=what, error_type=type(error).__name__
            )
            return None


__all__ = ["SimulatedRun", "SimulatedStart", "unfinished"]
