"""Flux chaîné en ajout seul sur PostgreSQL (ADR 0033) : mêmes règles et même empreinte que le journal fichier du
jalon 1.1, pour que les registres, le budget global et l'audit gardent leurs tests.

- Un ajout se fait dans **une** transaction, sous un verrou consultatif propre au flux (``pg_advisory_xact_lock``) :
  aucune bifurcation, même entre processus ; la contrainte ``PRIMARY KEY (stream, seq)`` le garantit en plus.
- Si ``build`` lève une exception, la transaction est annulée : rien n'est écrit.
- Le corps est stocké en texte JSON exact (``body_json``) ; l'empreinte se calcule sur sa forme canonique, comme dans
  le fichier. La lecture revérifie toute la chaîne ; un ajout revérifie l'enregistrement de tête.
- Les droits (``INSERT`` et ``SELECT`` seulement) et les déclencheurs empêchent toute modification ; seule une copie
  extérieure (point de contrôle signé) détecte la restauration d'une sauvegarde antérieure de toute la base.
"""

from __future__ import annotations

import hashlib
import json
import re
import stat
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final, overload

from sqlalchemy import Connection, Engine, text

from traderia.core.signing import CanonicalizationError
from traderia.storage.chained_log import (
    GENESIS,
    ChainedLog,
    ChainIntegrityError,
    Checkpoint,
    Record,
    check_checkpoint,
    record_hash,
)

CHAIN_TABLES: Final = frozenset({"document_registry", "loss_budget_journal", "audit_events", "checkpoint_log"})
_STREAM: Final = re.compile(r"^[a-z0-9][a-z0-9:._\-]{2,80}$")


def advisory_key(*parts: str) -> int:
    """Clé de verrou consultatif (64 bits signés) dérivée d'un nom stable."""
    return int.from_bytes(hashlib.sha256(":".join(parts).encode("utf-8")).digest()[:8], "big", signed=True)


def _record(row: Any, name: str) -> Record:
    try:
        body = json.loads(row.body_json)
    except ValueError as exc:
        raise ChainIntegrityError(f"{name}, enregistrement {row.seq} : corps illisible") from exc
    if not isinstance(body, dict):
        raise ChainIntegrityError(f"{name}, enregistrement {row.seq} : forme inattendue")
    record = Record(seq=int(row.seq), prev=str(row.prev_hash), body=body, hash=str(row.hash))
    if record_hash(record.seq, record.prev, record.body) != record.hash:
        raise ChainIntegrityError(f"{name}, enregistrement {record.seq} : empreinte invalide (modifié)")
    return record


def _verify(records: Sequence[Record], name: str) -> None:
    prev = GENESIS
    for position, record in enumerate(records):
        if record.seq != position:
            raise ChainIntegrityError(f"{name} : séquence rompue à {position} (enregistrement supprimé ?)")
        if record.prev != prev:
            raise ChainIntegrityError(f"{name}, enregistrement {record.seq} : chaînage rompu")
        prev = record.hash


class _Records(Sequence[Record]):
    """Vue paresseuse des enregistrements, dans la transaction d'ajout : la tête seule si ``build`` ne lit que la
    longueur et le dernier élément (audit), tout le flux vérifié si ``build`` le parcourt (registres)."""

    def __init__(self, connection: Connection, table: str, stream: str, name: str) -> None:
        self._conn, self._table, self._stream, self._name = connection, table, stream, name
        count = connection.execute(
            text(f"SELECT count(*), coalesce(max(seq), -1) FROM tia.{table} WHERE stream = :s"),  # noqa: S608 - liste fermée
            {"s": stream},
        ).one()
        if int(count[0]) != int(count[1]) + 1:
            raise ChainIntegrityError(f"{name} : séquence discontinue (enregistrement supprimé ?)")
        self._count = int(count[0])
        self._all: list[Record] | None = None

    def __len__(self) -> int:
        return self._count

    def _load(self) -> list[Record]:
        if self._all is None:
            rows = self._conn.execute(
                text(f"SELECT seq, prev_hash, hash, body_json FROM tia.{self._table} WHERE stream = :s ORDER BY seq"),  # noqa: S608 - table d'une liste fermée
                {"s": self._stream},
            )
            records = [_record(row, self._name) for row in rows]
            _verify(records, self._name)
            self._all = records
        return self._all

    @overload
    def __getitem__(self, index: int) -> Record: ...

    @overload
    def __getitem__(self, index: slice) -> Sequence[Record]: ...

    def __getitem__(self, index: int | slice) -> Record | Sequence[Record]:
        if isinstance(index, slice):
            return self._load()[index]
        position = index + self._count if index < 0 else index
        if not 0 <= position < self._count:
            raise IndexError(index)
        if self._all is not None:
            return self._all[position]
        row = self._conn.execute(
            text(f"SELECT seq, prev_hash, hash, body_json FROM tia.{self._table} WHERE stream = :s AND seq = :q"),  # noqa: S608 - table d'une liste fermée
            {"s": self._stream, "q": position},
        ).one()
        return _record(row, self._name)

    def __iter__(self) -> Iterator[Record]:
        return iter(self._load())


class PgChainedStream:
    def __init__(self, engine: Engine, table: str, stream: str) -> None:
        if table not in CHAIN_TABLES:
            raise ValueError(f"table chaînée inconnue : {table}")
        if not _STREAM.fullmatch(stream):
            raise ValueError(f"nom de flux invalide : {stream!r}")
        self._engine, self._table, self._stream = engine, table, stream

    @property
    def name(self) -> str:
        return f"{self._table}/{self._stream}"

    @property
    def stream(self) -> str:
        return self._stream

    @property
    def checkpoint_id(self) -> str:
        """Identifiant du flux dans les points de contrôle signés : ``pg:<table>:<flux>``."""
        return f"pg:{self._table}:{self._stream}"

    def read(self, checkpoint: Checkpoint | None = None) -> list[Record]:
        with self._engine.connect() as connection:
            records = list(_Records(connection, self._table, self._stream, self.name))
        if checkpoint is not None:
            check_checkpoint(records, checkpoint, self.name)
        return records

    def checkpoint(self) -> Checkpoint | None:
        records = self.read()
        return Checkpoint(records[-1].seq, records[-1].hash) if records else None

    def append(self, build: Callable[[Sequence[Record]], Mapping[str, Any]]) -> Record:
        with self._engine.begin() as connection:
            connection.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": advisory_key(self._table, self._stream)})
            records = _Records(connection, self._table, self._stream, self.name)
            body = dict(build(records))
            last = records[-1] if len(records) else None
            seq = len(records)
            prev = last.hash if last is not None else GENESIS
            try:
                digest = record_hash(seq, prev, body)
            except CanonicalizationError as exc:
                raise ValueError("corps d'enregistrement non canonique") from exc
            connection.execute(
                text(
                    f"INSERT INTO tia.{self._table} (stream, seq, prev_hash, hash, body_json) "  # noqa: S608 - table d'une liste fermée
                    "VALUES (:stream, :seq, :prev, :hash, :body)"
                ),
                {
                    "stream": self._stream,
                    "seq": seq,
                    "prev": prev,
                    "hash": digest,
                    "body": json.dumps(body, ensure_ascii=False, separators=(",", ":")),
                },
            )
            return Record(seq=seq, prev=prev, body=body, hash=digest)


@dataclass(frozen=True, slots=True)
class ImportResult:
    already_present: int
    imported: int
    head: Checkpoint | None


def import_chained_log(
    source: Path,
    target: PgChainedStream,
    *,
    taken_at: datetime,
    checkpoint: Checkpoint | None = None,
    check: Callable[[Record], None] | None = None,
) -> ImportResult:
    """Importe un journal fichier du jalon 1.1 dans un flux PostgreSQL, **à l'identique** : mêmes corps, mêmes
    séquences, mêmes empreintes (la tête PostgreSQL égale la tête du fichier). Reprise sans doublon après une
    interruption : la partie déjà importée doit être un préfixe exact du fichier. ``check`` revérifie chaque
    enregistrement avant toute écriture. Ensuite, le fichier reçoit le marqueur ``.migrated.json``, passe en lecture
    seule et n'est plus utilisable (une seule source de vérité, ADR 0033) ; il n'est ni modifié ni supprimé. Le
    marqueur, plutôt qu'un renommage, garantit qu'un service mal configuré échoue au lieu de repartir d'un registre
    vide.

    Les services qui écrivent dans ce journal doivent être arrêtés pendant l'import ; une écriture concurrente est
    détectée (la tête relue après le marquage diffère) et l'import est à relancer."""
    log = ChainedLog(source, allow_migrated=True)
    records = log.read(checkpoint)
    if check is not None:
        for record in records:  # tout est revérifié avant la moindre écriture (enveloppes signées, par exemple)
            check(record)
    existing = target.read()
    if len(existing) > len(records) or any(a.hash != b.hash for a, b in zip(existing, records, strict=False)):
        raise ChainIntegrityError(f"{target.name} : contenu différent du fichier {source.name}, import refusé")
    for record in records[len(existing) :]:

        def same(current: Sequence[Record], record: Record = record) -> Mapping[str, Any]:
            if len(current) != record.seq:
                raise ChainIntegrityError(f"{target.name} : écriture concurrente pendant l'import")
            return record.body

        written = target.append(same)
        if written.hash != record.hash:
            raise ChainIntegrityError(f"{target.name} : empreinte différente à {record.seq}")
    head = Checkpoint(records[-1].seq, records[-1].hash) if records else None
    marker = log.migrated_marker
    if not marker.exists():
        body = {
            "migrated_to": target.checkpoint_id,
            "migrated_at": taken_at.isoformat(),
            "head": None if head is None else {"seq": head.seq, "hash": head.hash},
        }
        marker.write_text(json.dumps(body, indent=2), encoding="utf-8")
    if log.checkpoint() != head:
        raise ChainIntegrityError(f"{source.name} : modifié pendant l'import, relancer l'import")
    for path in (source, source.with_name(source.name + ".head")):
        if path.exists():
            path.chmod(stat.S_IREAD)  # lecture seule : conservé pour l'audit, plus jamais écrit
    return ImportResult(len(existing), len(records) - len(existing), head)
