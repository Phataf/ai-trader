"""Issue de chaque intention d'entrée, avec l'événement d'audit qui la prouve : lue et écrite par le contrôle.

``tia.record_entry_outcome`` est la seule voie d'écriture. La base vérifie elle-même la preuve ; ici, un refus de la
base devient un code fermé (``OutcomeRefusal``), et toute autre erreur « on ne sait pas » (``EntryOutcomeError``). Une
panne n'est jamais lue comme « aucune intention sans issue ».

L'empreinte remise à la base est celle de l'**événement** (``AuditEvent.hash``), pas celle de l'enregistrement qui le
transporte dans le flux.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Any, Final
from uuid import UUID

from sqlalchemy import Engine, text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError

from traderia.core.contracts import AuditEvent

from . import roles as r
from .command_journal import DEFAULT_LOCK_TIMEOUT, DEFAULT_STATEMENT_TIMEOUT, _Limits


class EntryOutcome(StrEnum):
    ISSUED = "ISSUED"  # ouverture signée et auditée
    REFUSED = "REFUSED"
    NOT_JUDGED = "NOT_JUDGED"  # le service n'a pas pu juger
    LOST = "LOST"  # échue sans issue prouvée : la trace manque, et l'issue le dit


class OutcomeRefusal(StrEnum):
    """Refus de ``tia.record_entry_outcome`` (``roles.ENTRY_OUTCOME_REFUSALS``)."""

    UNKNOWN_INTENT = "UNKNOWN_INTENT"
    OUTCOME_FIXED = "OUTCOME_FIXED"  # une autre issue est déjà écrite
    COMMAND_EXISTS = "COMMAND_EXISTS"  # une ouverture est signée : elle n'est ni refusée, ni perdue
    COMMAND_MISMATCH = "COMMAND_MISMATCH"
    EVIDENCE_REFUSED = "EVIDENCE_REFUSED"  # l'événement d'audit ne prouve pas cette issue
    NOT_YET_EXPIRED = "NOT_YET_EXPIRED"
    DECISIONS_MISSING = "DECISIONS_MISSING"


_REFUSALS: Final = {sqlstate: OutcomeRefusal(name) for name, sqlstate in r.ENTRY_OUTCOME_REFUSALS.items()}

_SETTLED: Final = text(
    "SELECT EXISTS (SELECT 1 FROM tia.entry_outcomes WHERE intent_id = :intent_id) "
    "OR EXISTS (SELECT 1 FROM tia.order_commands WHERE intent_id = :intent_id)"
)
# L'échéance se lit aux deux horloges : la base refuserait une perte dite trop tôt.
_UNRESOLVED: Final = text(
    """SELECT i.intent_id, i.expires_at FROM tia.trade_intents AS i
    WHERE i.account_ref = :account_ref
    AND (CAST(:expired_at AS timestamptz) IS NULL OR i.expires_at <= least(:expired_at, clock_timestamp()))
    AND (CAST(:created_before AS timestamptz) IS NULL OR i.created_at < :created_before)
    AND NOT EXISTS (SELECT 1 FROM tia.entry_outcomes AS x WHERE x.intent_id = i.intent_id)
    AND NOT EXISTS (SELECT 1 FROM tia.order_commands AS o WHERE o.intent_id = i.intent_id)
    ORDER BY i.created_at, i.intent_id"""
)
_RECORD: Final = text("SELECT tia.record_entry_outcome(:intent_id, :outcome, :command_id, :stream, :seq, :hash)")


class EntryOutcomeError(RuntimeError):
    """Issue non lue, ou écrite sans confirmation."""


class OutcomeRefusedError(EntryOutcomeError):
    """Refus de la base : rien n'est écrit, et c'est certain."""

    def __init__(self, refusal: OutcomeRefusal) -> None:
        super().__init__(f"issue d'intention refusée : {refusal.value}")
        self.refusal = refusal


@dataclass(frozen=True, slots=True, kw_only=True)
class OpenIntent:
    """Intention enregistrée, sans commande ni issue."""

    intent_id: UUID
    expires_at: datetime


class PgEntryOutcomes:
    """``engine`` porte le rôle ``tia_control``."""

    def __init__(
        self,
        engine: Engine,
        *,
        lock_timeout: timedelta = DEFAULT_LOCK_TIMEOUT,
        statement_timeout: timedelta = DEFAULT_STATEMENT_TIMEOUT,
    ) -> None:
        self._engine = engine
        self._limits = _Limits(lock_timeout, statement_timeout)

    def settled(self, intent_id: UUID) -> bool:
        """L'intention a déjà une commande ou une issue : elle ne se rejuge pas."""
        [[found]] = self._run(_SETTLED, {"intent_id": intent_id}, "lecture de l'issue d'une intention impossible")
        return bool(found)

    def unresolved(
        self, account_ref: str, *, expired_at: datetime | None = None, created_before: datetime | None = None
    ) -> tuple[OpenIntent, ...]:
        """Intentions du compte sans commande ni issue, dans l'ordre de création ; seulement celles qui sont échues à
        ``expired_at``, ou créées avant ``created_before``, quand ces bornes sont données."""
        rows = self._run(
            _UNRESOLVED,
            {"account_ref": account_ref, "expired_at": expired_at, "created_before": created_before},
            "lecture des intentions sans issue impossible",
        )
        return tuple(OpenIntent(intent_id=row.intent_id, expires_at=row.expires_at) for row in rows)

    def record(
        self, intent_id: UUID, outcome: EntryOutcome, event: AuditEvent, *, command_id: UUID | None = None
    ) -> None:
        """Écrit l'issue, ou ne fait rien si la même est déjà écrite. Après une réponse perdue, l'appelant rappelle."""
        parameters = {
            "intent_id": intent_id,
            "outcome": outcome.value,
            "command_id": command_id,
            "stream": r.ENTRY_OUTCOME_AUDIT_STREAM,
            "seq": event.seq,
            "hash": event.hash,
        }
        self._run(_RECORD, parameters, "écriture de l'issue d'une intention impossible")

    def _run(self, statement: Any, parameters: Mapping[str, object], failure: str) -> list[Any]:
        try:
            with self._engine.begin() as connection:
                self._limits.apply(connection)
                return list(connection.execute(statement, parameters).all())
        except DBAPIError as error:
            refusal = _REFUSALS.get(str(getattr(error.orig, "sqlstate", None)))
            if refusal is not None:
                raise OutcomeRefusedError(refusal) from error
            raise EntryOutcomeError(failure) from error
        except SQLAlchemyError as error:
            raise EntryOutcomeError(failure) from error


__all__ = [
    "EntryOutcome",
    "EntryOutcomeError",
    "OpenIntent",
    "OutcomeRefusal",
    "OutcomeRefusedError",
    "PgEntryOutcomes",
]
