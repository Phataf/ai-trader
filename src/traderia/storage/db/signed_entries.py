"""Entrées signées d'un compte et numéros d'ordre rendus par le courtier (ADR 0048, amendement 2, partie A).

Le connecteur écrit le numéro dans ``tia.execution_reports``, juste après l'issue de l'entrée ; il relit ici toutes les
entrées du compte, chacune avec ses numéros. Une entrée sans numéro est rendue aussi : sa réponse s'est perdue, ou elle
n'est jamais partie. Chaque contenu est revérifié contre son empreinte ; une erreur ne rend jamais une liste partielle.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal
from typing import Final
from uuid import UUID

from sqlalchemy import Connection, Engine, text

from traderia.core.contracts import ExecutionReport, OrderCommand
from traderia.core.contracts.enums import Side

from .command_journal import DEFAULT_LOCK_TIMEOUT, DEFAULT_STATEMENT_TIMEOUT, _Limits
from .records import ContractStore, RecordIntegrityError, Stored, _load

_ENTRIES: Final = text(
    """SELECT o.payload, o.payload_sha256,
        array_remove(array_agg(DISTINCT r.order_ticket), NULL) AS order_tickets
    FROM tia.order_commands AS o
    LEFT JOIN tia.execution_reports AS r ON r.command_id = o.command_id AND r.account_ref = o.account_ref
    WHERE o.account_ref = :account_ref
    GROUP BY o.command_id
    ORDER BY o.created_at, o.command_id"""
)


@dataclass(frozen=True, slots=True, kw_only=True)
class SignedEntryRecord:
    """Une entrée signée. ``order_tickets`` est vide si aucun numéro n'est écrit pour elle."""

    command_id: UUID
    symbol: str
    side: Side
    volume_lots: Decimal
    stop_loss: Decimal
    order_tickets: frozenset[int]


def read_signed_entries(connection: Connection, account_ref: str) -> tuple[SignedEntryRecord, ...]:
    found = []
    for row in connection.execute(_ENTRIES, {"account_ref": account_ref}).all():
        command = _load(OrderCommand, row.payload, row.payload_sha256, "order_commands")
        if command.account_ref != account_ref:
            raise RecordIntegrityError("order_commands : entrée d'un autre compte")
        found.append(
            SignedEntryRecord(
                command_id=command.command_id,
                symbol=command.symbol,
                side=command.side,
                volume_lots=command.volume_lots,
                stop_loss=command.stop_loss,
                order_tickets=frozenset(int(ticket) for ticket in row.order_tickets),
            )
        )
    return tuple(found)


class PgSignedEntries:
    """Les entrées signées, lues par le contrôle quand une sortie doute d'une position
    (``runtime.position_origins``)."""

    def __init__(
        self,
        engine: Engine,
        *,
        lock_timeout: timedelta = DEFAULT_LOCK_TIMEOUT,
        statement_timeout: timedelta = DEFAULT_STATEMENT_TIMEOUT,
    ) -> None:
        self._engine = engine
        self._limits = _Limits(lock_timeout, statement_timeout)

    def __call__(self, account_ref: str) -> tuple[SignedEntryRecord, ...]:
        with self._engine.begin() as connection:
            self._limits.apply(connection)
            return read_signed_entries(connection, account_ref)


class PgOutcomeReportStore:
    """Écriture du compte rendu, sous ``tia_exec``. Ses délais sont ceux du journal des commandes : une base lente ne
    retient pas la suite du passage plus longtemps que le journal lui-même."""

    def __init__(
        self,
        engine: Engine,
        *,
        lock_timeout: timedelta = DEFAULT_LOCK_TIMEOUT,
        statement_timeout: timedelta = DEFAULT_STATEMENT_TIMEOUT,
    ) -> None:
        self._engine = engine
        self._contracts = ContractStore(engine)
        self._limits = _Limits(lock_timeout, statement_timeout)

    def put(self, model: ExecutionReport) -> Stored:
        with self._engine.begin() as connection:
            self._limits.apply(connection)
            return self._contracts.put(model, connection=connection)


__all__ = ["PgOutcomeReportStore", "PgSignedEntries", "SignedEntryRecord", "read_signed_entries"]
