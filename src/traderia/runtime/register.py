"""Adaptateur du registre virtuel (tâche 4.17b, ADR 0044) : ``RegisterPort`` sur le magasin PostgreSQL.

Il emballe la lecture en ``RegisterReading`` et traduit le conflit du magasin en ``RegisterConflictError``. Toute autre
erreur remonte telle quelle : écrite ou non, on ne le sait pas, et le service la note ``REGISTER_WRITE_FAILED``.
Aucune règle, aucun seuil : l'attente bornée du verrou est une constante du magasin.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Protocol

from traderia.control_service.ports import RegisterConflictError, RegisterReading
from traderia.core.contracts import LedgerEntry, MandateLedgerState
from traderia.storage.db.register import RegisterStoreConflictError


class RegisterStore(Protocol):
    def mandates(self, account_ref: str) -> frozenset[str]: ...

    def read(self, account_ref: str, mandate_id: str) -> tuple[list[LedgerEntry], MandateLedgerState | None]: ...

    def write(self, entries: Sequence[LedgerEntry], state: MandateLedgerState, *, after: datetime | None) -> None: ...


class Register:
    """Implémente ``RegisterPort`` et ``OpeningRegisterPort`` (typage structurel)."""

    def __init__(self, store: RegisterStore) -> None:
        self._store = store

    def mandates(self, account_ref: str) -> frozenset[str]:
        return self._store.mandates(account_ref)

    def register(self, account_ref: str, mandate_id: str) -> RegisterReading:
        entries, last = self._store.read(account_ref, mandate_id)
        return RegisterReading(entries=tuple(entries), last_state=last)

    def record(self, entries: Sequence[LedgerEntry], state: MandateLedgerState, *, after: datetime | None) -> None:
        try:
            self._store.write(entries, state, after=after)
        except RegisterStoreConflictError as conflict:
            raise RegisterConflictError(str(conflict)) from conflict
