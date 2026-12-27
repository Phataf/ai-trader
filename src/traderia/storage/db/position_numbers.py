"""Les tickets successifs d'une position, lus par le connecteur (ADR 0048, amendement 2, partie A).

``tia.position_tickets`` est écrite par l'émetteur (``ContractStore.position_tickets``), jamais ici.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Final

from sqlalchemy import Engine, text

from .command_journal import DEFAULT_LOCK_TIMEOUT, DEFAULT_STATEMENT_TIMEOUT, _Limits

_PAIRS: Final = text(
    """SELECT position_ticket, position_identifier FROM tia.position_tickets
    WHERE account_ref = :account_ref AND (
        position_ticket = ANY(:numbers) OR position_identifier = ANY(:numbers) OR position_identifier IN (
            SELECT position_identifier FROM tia.position_tickets
            WHERE account_ref = :account_ref AND position_ticket = ANY(:numbers)
        )
    )"""
)


class PgRecordedNumbers:
    """Paires (ticket, identifiant) de toute position qui porte l'un des numéros donnés. Lecture seule, rôle
    ``tia_exec``. Une erreur de la base remonte."""

    def __init__(
        self,
        engine: Engine,
        *,
        lock_timeout: timedelta = DEFAULT_LOCK_TIMEOUT,
        statement_timeout: timedelta = DEFAULT_STATEMENT_TIMEOUT,
    ) -> None:
        self._engine = engine
        self._limits = _Limits(lock_timeout, statement_timeout)

    def __call__(self, account_ref: str, numbers: frozenset[int]) -> frozenset[tuple[int, int]]:
        with self._engine.begin() as connection:
            self._limits.apply(connection)
            rows = connection.execute(_PAIRS, {"account_ref": account_ref, "numbers": sorted(numbers)}).all()
        return frozenset((int(row.position_ticket), int(row.position_identifier)) for row in rows)


__all__ = ["PgRecordedNumbers"]
