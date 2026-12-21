"""Faits que la racine tire du journal durable des commandes (ADR 0044, jalon 1.7.3).

- ``JournalEntriesReader`` : les ordres d'entrée d'un compte sans issue certaine. « Définitif » a une seule définition,
  ``TRANSITIONS`` de la passerelle : un état sans suite possible. Une lecture impossible ou un journal abîmé rend
  ``None``, qui refuse toute entrée nouvelle ; jamais « aucune entrée en cours ». Ce fait sert au jugement, **avant** la
  signature. L'envoi ne le relit pas : ``tia.move_command`` refait sa propre vérification quand une entrée part.
- ``CommandOutcomeReader`` : l'état d'une commande de sortie, pour le suivi des sorties et leur signataire. Une
  fermeture ne se remplace que sur ``EXPIRED`` écrit : une sortie échue que plus rien ne balaie est donc un journal
  critique.

Aucun de ces lecteurs n'est encore remis à ``ControlFactsReader`` ni au signataire : la composition du service le fera.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol
from uuid import UUID

from sqlalchemy import Connection

from traderia.control.exits import CommandReading
from traderia.control.risk.assemble import UnsettledEntries
from traderia.control_service.unsettled import SignedEntry, unsettled_entries
from traderia.core.contracts.enums import CommandStatus
from traderia.core.ports import Clock
from traderia.mt5.dispatch import TRANSITIONS
from traderia.observability.logging import get_logger
from traderia.storage.db.command_journal import CommandJournalError, CommandState

_log = get_logger(__name__)


class EntryStates(Protocol):
    def entries(self, account_ref: str) -> tuple[CommandState, ...]: ...


class CommandStates(Protocol):
    def states_of(
        self, command_ids: Iterable[UUID], *, connection: Connection | None = None
    ) -> Mapping[UUID, CommandState]: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class JournalEntries:
    signed: tuple[SignedEntry, ...]  # tous les ordres d'entrée du compte
    never_sent: tuple[UUID, ...]  # échus à ``as_of``, jamais remis : ils bloquent encore, le balayage les lèvera


def _settled_at(state: CommandState) -> datetime | None:
    return None if state.status in TRANSITIONS else state.noted_at


class JournalEntriesReader:
    """Un moteur connecté sous ``tia_control`` derrière ``states``. Aucun état entre deux lectures."""

    def __init__(self, states: EntryStates, *, clock: Clock) -> None:
        self._states = states
        self._clock = clock

    def read(self, account_ref: str, *, as_of: datetime) -> JournalEntries | None:
        found = self._found(account_ref)
        return None if found is None else _entries(found, as_of)

    def unsettled_entries(self, account_ref: str, *, as_of: datetime) -> UnsettledEntries | None:
        """Fait ``unsettled_entries`` du port de contrôle, daté de sa propre lecture."""
        found = self._found(account_ref)
        if found is None:
            return None
        entries = _entries(found, as_of)
        fact = unsettled_entries(entries.signed, as_of=as_of, read_at=self._clock.now())
        if fact.command_ids:
            _tell_unsettled(account_ref, [s for s in found if s.command_id in fact.command_ids], entries, fact.read_at)
        return fact

    def _found(self, account_ref: str) -> tuple[CommandState, ...] | None:
        try:
            return self._states.entries(account_ref)
        except CommandJournalError as error:
            _log.warning("runtime.journal_read_failed", account_ref=account_ref, error=type(error).__name__)
            return None


def _entries(found: Iterable[CommandState], as_of: datetime) -> JournalEntries:
    states = tuple(found)
    return JournalEntries(
        signed=tuple(SignedEntry(command_id=state.command_id, settled_at=_settled_at(state)) for state in states),
        never_sent=tuple(
            state.command_id for state in states if state.status is CommandStatus.PENDING and state.expires_at <= as_of
        ),
    )


def _tell_unsettled(
    account_ref: str, unsettled: list[CommandState], entries: JournalEntries, read_at: datetime
) -> None:
    """Le compte est retenu : qui, dans quel état, depuis quand. Les âges se comptent à l'horloge du lecteur."""
    ages = {state.command_id: int((read_at - state.created_at).total_seconds()) for state in unsettled}
    _log.warning(
        "runtime.entries_unsettled",
        account_ref=account_ref,
        oldest_seconds=max(ages.values()),
        entries=[
            {"command_id": str(s.command_id), "status": s.status.value, "age_seconds": ages[s.command_id]}
            for s in unsettled
        ],
        never_sent=[str(command_id) for command_id in entries.never_sent],
    )


class CommandOutcomeReader:
    """``ReadCommand`` du suivi des sorties, sur la base. Une lecture impossible lève : jamais une absence, ni
    ``PENDING``."""

    def __init__(self, states: CommandStates, *, clock: Clock, sweep_period: timedelta) -> None:
        self._states = states
        self._clock = clock
        self._sweep_period = sweep_period

    def __call__(self, command_id: UUID) -> CommandReading | None:
        return self.many((command_id,)).get(command_id)

    def many(
        self, command_ids: Iterable[UUID], *, connection: Connection | None = None
    ) -> Mapping[UUID, CommandReading]:
        """Issues lues en une fois, sur la connexion de l'appelant s'il en tient une ; une commande inconnue de la base
        est absente du résultat."""
        states = self._states.states_of(command_ids, connection=connection)
        now = self._clock.now()
        for state in states.values():
            self._tell_unswept(state, now)
        return {command_id: _reading(state) for command_id, state in states.items()}

    def _tell_unswept(self, state: CommandState, now: datetime) -> None:
        late = now - state.expires_at
        if not state.is_entry and state.status is CommandStatus.PENDING and late > self._sweep_period:
            _log.critical(
                "runtime.exit_expiry_unwritten",
                command_id=str(state.command_id),
                account_ref=state.account_ref,
                late_seconds=int(late.total_seconds()),
            )


def _reading(state: CommandState) -> CommandReading:
    return CommandReading(status=state.status, at=state.noted_at or state.created_at, reason=state.reason or "")


__all__ = ["CommandOutcomeReader", "CommandStates", "EntryStates", "JournalEntries", "JournalEntriesReader"]
