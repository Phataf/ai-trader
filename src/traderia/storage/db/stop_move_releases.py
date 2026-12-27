"""Levée d'un déplacement de stop sans issue, lue et écrite par le connecteur (ADR 0048, amendement 1, § 3).

``tia.release_stop_move`` est la seule voie d'écriture. La base revérifie la commande, la position, le bail et les deux
lectures ; un refus devient un code fermé (``ReleaseRefusal``), et toute autre erreur « on ne sait pas »
(``StopMoveReleaseError``). Rien n'est retenté ici : après une réponse perdue, l'appelant relit la base.

Le bail présenté est celui des **lectures**, pas celui du moment : un bail repris entre-temps les rend sans valeur.
``storage`` n'importe pas ``mt5`` : une lecture se reconnaît à sa forme.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Final, Protocol
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from . import roles as r
from .budget import ConnectorLease, LeaseError
from .command_journal import DEFAULT_LOCK_TIMEOUT, DEFAULT_STATEMENT_TIMEOUT, _Limits, _sqlstate
from .records import RecordIntegrityError
from .signed_entries import SignedEntryRecord, read_signed_entries


class ReleaseRefusal(StrEnum):
    """Refus de ``tia.release_stop_move`` (``roles.STOP_MOVE_RELEASE_REFUSALS``)."""

    UNKNOWN_COMMAND = "UNKNOWN_COMMAND"
    NOT_A_STOP_MOVE = "NOT_A_STOP_MOVE"
    OTHER_POSITION = "OTHER_POSITION"
    LEASE_NOT_HELD = "LEASE_NOT_HELD"
    LEASE_STALE = "LEASE_STALE"
    RELEASE_FIXED = "RELEASE_FIXED"  # déjà levée avec d'autres lectures
    NOT_UNKNOWN = "NOT_UNKNOWN"  # en cours d'envoi, jamais partie, ou issue connue
    READINGS_REFUSED = "READINGS_REFUSED"  # une seule lecture, trop proches, ou commencées trop tôt
    READING_IN_THE_FUTURE = "READING_IN_THE_FUTURE"


_REFUSALS: Final = {sqlstate: ReleaseRefusal(name) for name, sqlstate in r.STOP_MOVE_RELEASE_REFUSALS.items()}

_PENDING: Final = text(
    """SELECT m.command_id, (m.payload::jsonb ->> 'position_ticket')::bigint AS position_ticket, t.noted_at,
    ARRAY(SELECT p.position_identifier FROM tia.position_tickets AS p WHERE p.account_ref = h.account_ref
    AND p.position_ticket = (m.payload::jsonb ->> 'position_ticket')::bigint) AS identifiers
    FROM tia.command_journal_heads AS h
    JOIN tia.command_transitions AS t ON t.command_id = h.command_id AND t.seq = h.last_seq
    JOIN tia.management_commands AS m ON m.command_id = h.command_id
    WHERE h.account_ref = :account_ref AND t.after_status = 'UNKNOWN' AND m.action = 'MOVE_STOP'
    AND NOT EXISTS (SELECT 1 FROM tia.stop_move_releases AS s WHERE s.command_id = h.command_id)
    ORDER BY t.noted_at, m.command_id"""
)
_RELEASED: Final = text(
    """SELECT s.command_id, s.position_ticket, s.first_reading_id, s.second_reading_id,
    ARRAY(SELECT p.position_identifier FROM tia.position_tickets AS p WHERE p.account_ref = s.account_ref
    AND p.position_ticket = s.position_ticket) AS identifiers
    FROM tia.stop_move_releases AS s WHERE s.account_ref = :account_ref ORDER BY s.recorded_at, s.command_id"""
)
_RELEASE: Final = text(
    "SELECT tia.release_stop_move(:command_id, :position_ticket, :first_id, :first_started_at, :first_ended_at, "
    ":second_id, :second_started_at, :second_ended_at, :session_epoch, :process_id, :generation)"
)


class StopMoveReleaseError(RuntimeError):
    """Levées non lues, ou levée écrite sans confirmation. L'appelant ne libère rien."""


class ReleaseRefusedError(StopMoveReleaseError):
    """Refus de la base : rien n'est écrit, et c'est certain."""

    def __init__(self, refusal: ReleaseRefusal) -> None:
        super().__init__(f"levée d'un déplacement de stop refusée : {refusal.value}")
        self.refusal = refusal


class PositionsReading(Protocol):
    """Lecture valable des positions (``mt5.attested_positions.AttestedPositions``)."""

    @property
    def reading_id(self) -> UUID: ...
    @property
    def started_at(self) -> datetime: ...
    @property
    def ended_at(self) -> datetime: ...
    @property
    def session_epoch(self) -> int: ...
    @property
    def lease_generation(self) -> int: ...


@dataclass(frozen=True, slots=True)
class UnknownStopMove:
    """Déplacement de stop ``UNKNOWN`` du compte, sans levée."""

    command_id: UUID
    position_ticket: int
    unknown_since: datetime  # horloge du connecteur
    identifiers: frozenset[int] = frozenset()  # notés en base pour ce ticket (``tia.position_tickets``)


@dataclass(frozen=True, slots=True)
class ReleasedStopMove:
    command_id: UUID
    position_ticket: int
    reading_ids: tuple[UUID, UUID]
    identifiers: frozenset[int] = frozenset()


@dataclass(frozen=True, slots=True, kw_only=True)
class StopMoves:
    pending: tuple[UnknownStopMove, ...]
    released: tuple[ReleasedStopMove, ...]


class PgStopMoveReleases:
    """``lease`` : le bail du compte, dont le moteur porte le rôle ``tia_exec``."""

    def __init__(
        self,
        lease: ConnectorLease,
        *,
        lock_timeout: timedelta = DEFAULT_LOCK_TIMEOUT,
        statement_timeout: timedelta = DEFAULT_STATEMENT_TIMEOUT,
    ) -> None:
        self._lease = lease
        self._limits = _Limits(lock_timeout, statement_timeout)

    def moves(self) -> StopMoves:
        """Une levée écrite entre les deux lectures paraît dans les deux listes, jamais dans aucune."""
        account = {"account_ref": self._lease.account_ref}
        failure = "lecture des déplacements de stop sans issue impossible"
        pending, released = self._run([(_PENDING, account), (_RELEASED, account)], failure)
        return StopMoves(
            pending=tuple(
                UnknownStopMove(row.command_id, row.position_ticket, row.noted_at, frozenset(row.identifiers))
                for row in pending
            ),
            released=tuple(
                ReleasedStopMove(
                    row.command_id,
                    row.position_ticket,
                    (row.first_reading_id, row.second_reading_id),
                    frozenset(row.identifiers),
                )
                for row in released
            ),
        )

    def entries(self) -> tuple[SignedEntryRecord, ...]:
        """Toutes les entrées signées du compte : elles disent de laquelle vient une position ouverte."""
        try:
            with self._lease.engine.begin() as connection:
                self._limits.apply(connection)
                return read_signed_entries(connection, self._lease.account_ref)
        except (SQLAlchemyError, RecordIntegrityError) as error:
            raise StopMoveReleaseError("lecture des entrées signées impossible") from error

    def release(
        self, command_id: UUID, position_ticket: int, *, first: PositionsReading, second: PositionsReading
    ) -> None:
        """Écrit la levée, ou ne fait rien si la même est déjà écrite."""
        try:
            generation = self._lease.token()
        except LeaseError as error:
            raise ReleaseRefusedError(ReleaseRefusal.LEASE_NOT_HELD) from error
        if not first.lease_generation == second.lease_generation == generation:
            raise ReleaseRefusedError(ReleaseRefusal.LEASE_NOT_HELD)
        if first.session_epoch != second.session_epoch:
            raise ReleaseRefusedError(ReleaseRefusal.READINGS_REFUSED)
        parameters = {
            "command_id": command_id,
            "position_ticket": position_ticket,
            "first_id": first.reading_id,
            "first_started_at": first.started_at,
            "first_ended_at": first.ended_at,
            "second_id": second.reading_id,
            "second_started_at": second.started_at,
            "second_ended_at": second.ended_at,
            "session_epoch": second.session_epoch,
            "process_id": self._lease.process_id,
            "generation": generation,
        }
        self._run([(_RELEASE, parameters)], "écriture de la levée d'un déplacement de stop sans confirmation")

    def _run(self, statements: list[tuple[Any, Mapping[str, object]]], failure: str) -> list[list[Any]]:
        try:
            with self._lease.engine.begin() as connection:
                self._limits.apply(connection)
                return [list(connection.execute(statement, values).all()) for statement, values in statements]
        except DBAPIError as error:
            refusal = _REFUSALS.get(_sqlstate(error))
            if refusal is not None:
                raise ReleaseRefusedError(refusal) from error
            raise StopMoveReleaseError(failure) from error
        except SQLAlchemyError as error:
            raise StopMoveReleaseError(failure) from error


__all__ = [
    "PgStopMoveReleases",
    "PositionsReading",
    "ReleaseRefusal",
    "ReleaseRefusedError",
    "ReleasedStopMove",
    "StopMoveReleaseError",
    "StopMoves",
    "UnknownStopMove",
]
