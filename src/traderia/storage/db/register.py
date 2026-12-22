"""Registre virtuel d'un couple (compte, mandat) et propriétaires des commandes, en PostgreSQL (tâche 4.17b).

Aucune migration : tables de la 0001. ``tia_control`` écrit les écritures et les états ; un autre rôle est refusé par
la base (moindre privilège), et la transaction entière est annulée.

- ``read`` : la chaîne comptable revérifiée (séquence, chaînage, empreintes) et le dernier état par ``as_of``, relu et
  revérifié, dans un même instantané (``REPEATABLE READ``).
- ``write`` : écritures et état **tout ou rien**, sous le verrou consultatif du registre (``ledger``, compte, mandat,
  le même que ``ContractStore``) ; l'attente de tout verrou est bornée par ``REGISTER_LOCK_TIMEOUT_SECONDS``, à son
  terme l'écriture échoue (``lock_not_available``) et rien n'est écrit. Une réécriture identique est sans effet. Un
  dernier état qui n'est plus celui qui a été lu (``after``), une tête de chaîne qui a avancé ou un autre contenu sous
  une clé existante lèvent ``RegisterStoreConflictError`` ; rien n'est écrit.
- ``mandates`` : mandats qui ont un registre pour ce compte, écriture ou état. Une lecture, sans vérifier les contenus.
- ``command_owners`` : mandat de chaque commande d'ouverture signée du compte (``order_commands`` et la décision de
  risque qu'elle cite). Les commandes de gestion n'en font pas partie : l'attribution d'une position ne lit que ses
  entrées (``traderia.cycles.deals``), et une position sans mandat connu est refusée, jamais mal attribuée.

Ce module ne connaît ni le service de contrôle ni ses ports : l'adaptateur est ``traderia.runtime.register``.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Final
from uuid import UUID

from sqlalchemy import Connection, Engine, text

from traderia.core.contracts import LedgerEntry, MandateLedgerState
from traderia.core.signing import chain_hash
from traderia.storage.db.records import (
    GENESIS,
    ContractStore,
    RecordConflictError,
    RecordError,
    RecordIntegrityError,
    _load,
)
from traderia.storage.db.streams import advisory_key

REGISTER_LOCK_TIMEOUT_SECONDS: Final = 2  # borne d'attente d'un verrou de base, pas une règle de risque


class RegisterStoreConflictError(RecordError):
    """Le registre a changé depuis sa lecture, ou une clé existe déjà avec un autre contenu : rien n'a été écrit."""


_OWNERS: Final = text(
    "SELECT o.command_id, d.mandate_id FROM tia.order_commands o "
    "JOIN tia.risk_decisions d ON d.decision_id = o.risk_decision_id WHERE o.account_ref = :a"
)
_MANDATES: Final = text(
    "SELECT mandate_id FROM tia.ledger_entries WHERE account_ref = :a "
    "UNION SELECT mandate_id FROM tia.ledger_states WHERE account_ref = :a"
)
_ENTRIES: Final = text(
    "SELECT payload, payload_sha256 FROM tia.ledger_entries WHERE account_ref = :a AND mandate_id = :m ORDER BY seq"
)
_LAST_STATE: Final = text(
    "SELECT payload, payload_sha256 FROM tia.ledger_states WHERE account_ref = :a AND mandate_id = :m "
    "ORDER BY as_of DESC LIMIT 1"
)
_STATE_AT: Final = text(
    "SELECT payload, payload_sha256 FROM tia.ledger_states WHERE account_ref = :a AND mandate_id = :m AND as_of = :t"
)
_HEAD: Final = text(
    "SELECT seq, hash FROM tia.ledger_entries WHERE account_ref = :a AND mandate_id = :m ORDER BY seq DESC LIMIT 1"
)
_KNOWN: Final = text("SELECT entry_id FROM tia.ledger_entries WHERE entry_id = ANY(:ids)")


class PgRegisterStore:
    """Le moteur porte le rôle ``tia_control`` (écriture) ; la base refuse tout autre écrivain."""

    def __init__(self, engine: Engine) -> None:
        self._engine = engine
        self._contracts = ContractStore(engine)

    def command_owners(self, account_ref: str) -> dict[UUID, str]:
        with self._engine.connect() as connection:
            rows = connection.execute(_OWNERS, {"a": account_ref}).all()
        return {UUID(str(command_id)): str(mandate_id) for command_id, mandate_id in rows}

    def mandates(self, account_ref: str) -> frozenset[str]:
        with self._engine.connect() as connection:
            rows = connection.execute(_MANDATES, {"a": account_ref}).all()
        return frozenset(str(mandate_id) for (mandate_id,) in rows)

    def read(self, account_ref: str, mandate_id: str) -> tuple[list[LedgerEntry], MandateLedgerState | None]:
        key = {"a": account_ref, "m": mandate_id}
        connection = self._engine.connect().execution_options(isolation_level="REPEATABLE READ")
        with connection, connection.begin():  # un seul instantané : la chaîne et son dernier état
            rows = connection.execute(_ENTRIES, key).all()
            last = connection.execute(_LAST_STATE, key).first()
        entries = [_load(LedgerEntry, row.payload, row.payload_sha256, "ledger_entries") for row in rows]
        _check_chain(entries, account_ref, mandate_id)
        state = None if last is None else _load(MandateLedgerState, last.payload, last.payload_sha256, "ledger_states")
        if state is not None and (state.account_ref, state.mandate_id) != (account_ref, mandate_id):
            raise RecordIntegrityError(f"registre {account_ref}/{mandate_id} : état d'un autre couple")
        return entries, state

    def write(self, entries: Sequence[LedgerEntry], state: MandateLedgerState, *, after: datetime | None) -> None:
        couple = (state.account_ref, state.mandate_id)
        if any((e.account_ref, e.mandate_id) != couple for e in entries):
            raise ValueError("écritures et état d'un même couple (compte, mandat) seulement")
        key = {"a": couple[0], "m": couple[1]}
        with self._engine.begin() as tx:
            tx.execute(text(f"SET LOCAL lock_timeout = '{int(REGISTER_LOCK_TIMEOUT_SECONDS)}s'"))
            tx.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": advisory_key("ledger", *couple)})
            if self._already(tx, entries, state, key):
                return
            last = tx.execute(_LAST_STATE, key).first()
            last_at = (
                None
                if last is None
                else _load(MandateLedgerState, last.payload, last.payload_sha256, "ledger_states").as_of
            )
            if last_at != after:
                raise RegisterStoreConflictError("le dernier état n'est plus celui qui a été lu")
            self._append(tx, entries, key)
            try:
                self._contracts.put(state, connection=tx)
            except RecordConflictError as conflict:
                raise RegisterStoreConflictError("même instant, autre état") from conflict

    def _already(
        self, tx: Connection, entries: Sequence[LedgerEntry], state: MandateLedgerState, key: dict[str, str]
    ) -> bool:
        """Réécriture identique : même état au même instant et toutes les écritures déjà présentes."""
        row = tx.execute(_STATE_AT, {**key, "t": state.as_of}).first()
        if row is None or _load(MandateLedgerState, row.payload, row.payload_sha256, "ledger_states") != state:
            return False
        ids = [e.entry_id for e in entries]
        known = {UUID(str(r.entry_id)) for r in tx.execute(_KNOWN, {"ids": ids}).all()} if ids else set()
        if len(known) != len(set(ids)):
            return False
        for entry in entries:
            self._put_entry(tx, entry)  # déjà présente : l'empreinte doit être la même, sinon conflit
        return True

    def _append(self, tx: Connection, entries: Sequence[LedgerEntry], key: dict[str, str]) -> None:
        head = tx.execute(_HEAD, key).first()
        seq, prev = (-1, GENESIS) if head is None else (int(head.seq), str(head.hash))
        ids = [e.entry_id for e in entries]
        known = {UUID(str(r.entry_id)) for r in tx.execute(_KNOWN, {"ids": ids}).all()} if ids else set()
        for entry in entries:
            if entry.entry_id in known:
                self._put_entry(tx, entry)
                continue
            if chain_hash(entry) != entry.hash:
                raise RecordIntegrityError("entrée comptable : empreinte invalide")
            if entry.seq != seq + 1 or entry.prev_hash != prev:
                raise RegisterStoreConflictError("la tête du registre a avancé")
            self._put_entry(tx, entry)
            seq, prev = entry.seq, str(entry.hash)

    def _put_entry(self, tx: Connection, entry: LedgerEntry) -> None:
        try:
            self._contracts.put(entry, connection=tx)
        except RecordConflictError as conflict:
            raise RegisterStoreConflictError("même identifiant, autre contenu") from conflict


def _check_chain(entries: Sequence[LedgerEntry], account_ref: str, mandate_id: str) -> None:
    prev = GENESIS
    for position, entry in enumerate(entries):
        if entry.seq != position or entry.prev_hash != prev or chain_hash(entry) != entry.hash:
            raise RecordIntegrityError(f"registre comptable {account_ref}/{mandate_id} : rompu à {position}")
        prev = entry.hash
