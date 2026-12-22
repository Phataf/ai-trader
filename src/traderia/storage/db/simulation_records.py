"""Ce que la base dit des sessions simulées passées : lecture seule, sous ``tia_control``.

Une valeur absente reste absente : sans état du registre ou sans photographie, ``last_state`` ou ``last_snapshot`` rend
``None``, et l'appelant ne peut pas conclure « rien d'ouvert ». Toute panne de la base remonte.
"""

from __future__ import annotations

from typing import Final
from uuid import UUID

from sqlalchemy import Engine, text

from traderia.core.contracts import (
    AccountSnapshot,
    DealRecord,
    ManagementCommand,
    MandateLedgerState,
    OrderCommand,
)

from .records import ContractStore, _load

_LAST_STATE: Final = text(
    "SELECT payload, payload_sha256 FROM tia.ledger_states WHERE account_ref = :a ORDER BY as_of DESC LIMIT 1"
)
_STATES: Final = text(
    "SELECT payload, payload_sha256 FROM tia.ledger_states WHERE account_ref = :a AND mandate_id = :m ORDER BY as_of"
)
_DEALS: Final = text(
    "SELECT payload, payload_sha256 FROM tia.deals WHERE account_ref = :a ORDER BY executed_at, deal_ticket"
)
_LAST_SNAPSHOT: Final = text(
    "SELECT payload, payload_sha256 FROM tia.account_snapshots WHERE account_ref = :a ORDER BY captured_at DESC LIMIT 1"
)
_COMMANDED: Final = text(
    "SELECT account_ref FROM tia.order_commands UNION SELECT account_ref FROM tia.management_commands"
)
_NUMBERED: Final = text("SELECT DISTINCT account_ref FROM tia.deals WHERE login = :login AND server = :server")


class SimulationRecords:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._contracts = ContractStore(engine)

    def last_state(self, account_ref: str) -> MandateLedgerState | None:
        with self._engine.connect() as connection:
            row = connection.execute(_LAST_STATE, {"a": account_ref}).first()
        return None if row is None else _load(MandateLedgerState, row.payload, row.payload_sha256, "ledger_states")

    def register_states(self, account_ref: str, mandate_id: str) -> tuple[MandateLedgerState, ...]:
        """Tous les états gardés du registre, du plus ancien au plus récent."""
        with self._engine.connect() as connection:
            rows = connection.execute(_STATES, {"a": account_ref, "m": mandate_id}).all()
        return tuple(_load(MandateLedgerState, row.payload, row.payload_sha256, "ledger_states") for row in rows)

    def transactions(self, account_ref: str) -> tuple[DealRecord, ...]:
        with self._engine.connect() as connection:
            rows = connection.execute(_DEALS, {"a": account_ref}).all()
        return tuple(_load(DealRecord, row.payload, row.payload_sha256, "deals") for row in rows)

    def last_snapshot(self, account_ref: str) -> AccountSnapshot | None:
        with self._engine.connect() as connection:
            row = connection.execute(_LAST_SNAPSHOT, {"a": account_ref}).first()
        return None if row is None else _load(AccountSnapshot, row.payload, row.payload_sha256, "account_snapshots")

    def accounts_with_commands(self) -> frozenset[str]:
        with self._engine.connect() as connection:
            return frozenset(str(ref) for ref in connection.execute(_COMMANDED).scalars())

    def names_of_number(self, login: int, server: str) -> frozenset[str]:
        """Comptes de la base dont une transaction porte déjà ce numéro sur ce serveur."""
        with self._engine.connect() as connection:
            found = connection.execute(_NUMBERED, {"login": login, "server": server}).scalars()
            return frozenset(str(ref) for ref in found)

    def command(self, command_id: UUID) -> OrderCommand | ManagementCommand | None:
        order = self._contracts.get(OrderCommand, command_id=command_id)
        return order if order is not None else self._contracts.get(ManagementCommand, command_id=command_id)


__all__ = ["SimulationRecords"]
