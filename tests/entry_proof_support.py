"""Banc de la preuve d'audit des intentions d'entrée, sans PostgreSQL.

Vrais : l'émetteur et sa signature, le journal d'audit chaîné, l'écriture des preuves, le pas « intention ».

Fictifs : la base. ``MemoryOutcomes`` applique les mêmes refus que ``tia.record_entry_outcome``, dans le même ordre, sur
les lignes de ``MemoryStore`` : un essai ne peut pas passer ici avec une preuve que la base refuserait. Les droits, les
verrous et la concurrence se prouvent sur PostgreSQL (``tests/integration/test_pg_entry_outcomes.py``).

``fail`` met une écriture en panne ; ``die`` coupe le processus juste **après** elle (``Cut`` n'est pas une
``Exception`` : rien ne peut la retenir).
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast
from uuid import UUID

import pytest
from sqlalchemy import Engine

from tests.factories import NOW
from tests.unit.test_compliance_rules import risk
from tests.unit.test_control_commands import BINDING, RING, SETTINGS, _rejected_risk, compliance
from tests.unit.test_control_refused_decisions import MemoryStore
from tests.unit.test_runtime_entry_sending import Queue
from traderia.control import issuance
from traderia.control.entry_proofs import EntryProofs
from traderia.control.issuance import CommandIssuer
from traderia.control_service.outcomes import Judged, Judgement
from traderia.core.contracts import AuditEvent, OrderCommand, TradeIntent
from traderia.core.ports import FixedClock
from traderia.runtime.entry_sending import SignedEntrySender
from traderia.storage.audit import AuditLog
from traderia.storage.db.entry_outcomes import (
    EntryOutcome,
    EntryOutcomeError,
    OpenIntent,
    OutcomeRefusal,
    OutcomeRefusedError,
)
from traderia.storage.db.queues import Message

A = "xm-demo-a"
AT = NOW + timedelta(seconds=1)
SWEEP = timedelta(seconds=5)
ACTIONS = {
    EntryOutcome.ISSUED: "order_command.issued",
    EntryOutcome.REFUSED: "order_command.refused",
    EntryOutcome.NOT_JUDGED: "entry_intent.not_judged",
    EntryOutcome.LOST: "entry_intent.lost",
}


class Cut(BaseException):
    """Le processus meurt ici."""


class Fragile:
    """Une écriture que l'essai met en panne, ou après laquelle il coupe le processus."""

    def __init__(self) -> None:
        self.fail = self.die = False
        self.tried = 0

    def before(self, error: Exception) -> None:
        self.tried += 1
        if self.fail:
            raise error

    def after(self) -> None:
        if self.die:
            raise Cut


class FragileAudit:
    """Journal d'audit réel, dont l'écriture peut échouer."""

    def __init__(self, log: AuditLog) -> None:
        self.log, self.writes = log, Fragile()

    def record(self, category: Any, action: str, **over: Any) -> AuditEvent:
        self.writes.before(OSError("texte-interne"))
        event = self.log.record(category, action, **over)
        self.writes.after()
        return event


class MemoryOutcomes:
    """``tia.entry_outcomes`` et sa seule voie d'écriture, en mémoire."""

    def __init__(self, store: MemoryStore, log: AuditLog, clock: FixedClock) -> None:
        self._store, self._log, self._clock = store, log, clock
        self.rows: dict[UUID, tuple[EntryOutcome, UUID | None, int]] = {}
        self.writes, self.reads = Fragile(), Fragile()

    # --- lectures

    def settled(self, intent_id: UUID) -> bool:
        self.reads.before(EntryOutcomeError("texte-interne"))
        return intent_id in self.rows or self._command_of(intent_id) is not None

    def unresolved(
        self, account_ref: str, *, expired_at: datetime | None = None, created_before: datetime | None = None
    ) -> tuple[OpenIntent, ...]:
        self.reads.before(EntryOutcomeError("texte-interne"))
        return tuple(
            OpenIntent(intent_id=wanted.intent_id, expires_at=wanted.expires_at)
            for wanted in self._store.of(TradeIntent)
            if wanted.account_ref == account_ref
            and (expired_at is None or wanted.expires_at <= expired_at)
            and (created_before is None or wanted.created_at < created_before)
            and wanted.intent_id not in self.rows
            and self._command_of(wanted.intent_id) is None
        )

    # --- écriture

    def record(
        self, intent_id: UUID, outcome: EntryOutcome, event: AuditEvent, *, command_id: UUID | None = None
    ) -> None:
        self.writes.before(EntryOutcomeError("texte-interne"))
        refusal = next(self._refusals(intent_id, outcome, event, command_id), None)
        if refusal is not None:
            raise OutcomeRefusedError(refusal)
        assert event.seq is not None
        self.rows.setdefault(intent_id, (outcome, command_id, event.seq))
        self.writes.after()

    def _refusals(
        self, intent_id: UUID, outcome: EntryOutcome, event: AuditEvent, command_id: UUID | None
    ) -> Iterator[OutcomeRefusal]:
        """Les refus de la fonction, dans son ordre : le premier compte."""
        wanted, own = self._store.rows.get((TradeIntent, intent_id)), self._command_of(intent_id)
        if wanted is None:
            yield OutcomeRefusal.UNKNOWN_INTENT
            return
        known = self.rows.get(intent_id)
        if known is not None:
            if known[:2] != (outcome, command_id):
                yield OutcomeRefusal.OUTCOME_FIXED
            return
        if outcome is EntryOutcome.ISSUED and (own is None or own != command_id):
            yield OutcomeRefusal.COMMAND_MISMATCH
        if outcome is not EntryOutcome.ISSUED and own is not None:
            yield OutcomeRefusal.COMMAND_EXISTS
        if not self._proves(wanted, outcome, event, command_id):
            yield OutcomeRefusal.EVIDENCE_REFUSED
        if outcome is EntryOutcome.LOST and wanted.expires_at > self._clock.now():
            yield OutcomeRefusal.NOT_YET_EXPIRED
        if outcome is EntryOutcome.REFUSED and event.payload.get("reason") == "assembly":
            named = {event.payload["risk_decision_id"], event.payload["compliance_decision_id"]}
            if named - {str(d.decision_id) for d in self._store.decisions() if d.intent_id == intent_id}:
                yield OutcomeRefusal.DECISIONS_MISSING

    def _proves(self, wanted: TradeIntent, outcome: EntryOutcome, event: AuditEvent, command_id: UUID | None) -> bool:
        return (
            event in self._log.events()
            and event.action == ACTIONS[outcome]
            and event.subject_id == str(wanted.intent_id)
            and event.payload.get("account_ref") == wanted.account_ref
            and (command_id is None or event.payload.get("command_id") == str(command_id))
        )

    def _command_of(self, intent_id: UUID) -> UUID | None:
        return next((c.command_id for c in self._store.of(OrderCommand) if c.intent_id == intent_id), None)

    def of(self, wanted: TradeIntent) -> EntryOutcome | None:
        found = self.rows.get(wanted.intent_id)
        return None if found is None else found[0]


class ProofBench:
    """Un compte, sa file et sa base. ``restart`` rend un service neuf sur les mêmes lignes : rien d'autre ne survit."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *intents: TradeIntent, now: datetime = AT):
        self.clock = FixedClock(now)
        self.store = MemoryStore(*intents)
        self.log = AuditLog(tmp_path / "audit.jsonl", self.clock, actor="control")
        self.audit = FragileAudit(self.log)
        self.outcomes = MemoryOutcomes(self.store, self.log, self.clock)
        self.places = {wanted.intent_id: place for place, wanted in enumerate(intents, start=1)}
        self.queue = Queue()
        self.queue.ready = [self.message(wanted) for wanted in intents]
        self.rejects: set[UUID] = set()  # intentions que le Risk Engine refuse
        self.answers: dict[UUID, Judgement] = {}
        self.judged: list[UUID] = []
        self.sent: list[UUID] = []
        monkeypatch.setattr(issuance, "ContractStore", lambda engine: self.store)
        self.restart()

    def restart(self) -> None:
        issuer = CommandIssuer(
            cast(Engine, self.store),
            audit=cast(AuditLog, self.audit),
            keyring=RING,
            binding=BINDING,
            settings=SETTINGS,
            outcomes=self.outcomes,
        )
        self.issuer = issuer
        self.proofs = EntryProofs(
            account_ref=A,
            audit=cast(AuditLog, self.audit),
            outcomes=self.outcomes,
            keep=issuer.keep_decisions,
            clock=self.clock,
        )
        self.sender = SignedEntrySender(
            account_ref=A,
            queue=self.queue,
            worker="control",
            judge=self.judge,
            issuer=issuer,
            send=self.send,
            clock=self.clock,
            proofs=self.proofs,
            sweep_period=SWEEP,
        )

    def judge(self, wanted: TradeIntent) -> Judgement:
        self.judged.append(wanted.intent_id)
        if wanted.intent_id in self.answers:
            return self.answers[wanted.intent_id]
        first = _rejected_risk(wanted.intent_id) if wanted.intent_id in self.rejects else risk(wanted.intent_id)
        at = {"decided_at": self.clock.now()}
        return Judged(A, first.model_copy(update=at), compliance(wanted.intent_id, **at))

    def send(self, signed: OrderCommand) -> object:
        self.sent.append(signed.intent_id)
        return signed

    def comes_back(self, wanted: TradeIntent) -> None:
        """Le bail du message a expiré : la file le rend."""
        self.queue.ready.insert(0, self.message(wanted, attempts=2))

    def message(self, wanted: TradeIntent, **over: Any) -> Message:
        return Queue.message(wanted, message_id=self.places[wanted.intent_id], **over)

    def events(self, wanted: TradeIntent) -> list[str]:
        return [event.action for event in self.log.events() if event.subject_id == str(wanted.intent_id)]

    def acked(self, wanted: TradeIntent) -> bool:
        return self.places[wanted.intent_id] in self.queue.acked


__all__ = ["ACTIONS", "AT", "SWEEP", "A", "Cut", "Fragile", "FragileAudit", "MemoryOutcomes", "ProofBench"]
