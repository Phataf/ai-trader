"""Issues des intentions pour le banc du service simulé entier : ``MemoryBase`` sert de base.

Double permissif : il garde la première issue et rien d'autre. Les refus de la base se vérifient dans
``tests/entry_proof_support.py`` et sur PostgreSQL.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, Protocol
from uuid import UUID

from traderia.core.contracts import AuditEvent, OrderCommand, TradeIntent
from traderia.storage.db.entry_outcomes import EntryOutcome, OpenIntent


class Rows(Protocol):
    intents: dict[UUID, TradeIntent]

    @property
    def commands_(self) -> Mapping[UUID, Any]: ...


class BaseOutcomes:
    def __init__(self, base: Rows) -> None:
        self._base = base
        self.rows: dict[UUID, EntryOutcome] = {}

    def settled(self, intent_id: UUID) -> bool:
        return intent_id in self.rows or intent_id in self._commanded()

    def unresolved(
        self, account_ref: str, *, expired_at: datetime | None = None, created_before: datetime | None = None
    ) -> tuple[OpenIntent, ...]:
        return tuple(
            OpenIntent(intent_id=wanted.intent_id, expires_at=wanted.expires_at)
            for wanted in self._base.intents.values()
            if wanted.account_ref == account_ref
            and (expired_at is None or wanted.expires_at <= expired_at)
            and (created_before is None or wanted.created_at < created_before)
            and not self.settled(wanted.intent_id)
        )

    def record(
        self, intent_id: UUID, outcome: EntryOutcome, event: AuditEvent, *, command_id: UUID | None = None
    ) -> None:
        assert event.subject_id == str(intent_id)
        assert (outcome is EntryOutcome.ISSUED) == (command_id is not None)
        self.rows.setdefault(intent_id, outcome)

    def _commanded(self) -> set[UUID]:
        return {c.intent_id for c in self._base.commands_.values() if isinstance(c, OrderCommand)}
