"""Flux chaîné en ajout seul sur PostgreSQL (ADR 0033) : mêmes règles et même empreinte que le journal fichier du
jalon 1.1, pour que les registres, le budget global et l'audit gardent leurs tests.

- **Registres et budget** : un ajout se fait dans **une** transaction, sous un verrou consultatif propre au flux
  (``pg_advisory_xact_lock``) : aucune bifurcation, même entre processus ; la contrainte ``PRIMARY KEY (stream, seq)``
  le garantit en plus.
- **Audit** (``FREE_TABLES``) : aucun verrou n'est gardé pendant que le programme prépare la ligne. Un programme figé à
  ce moment ne retient donc l'audit de personne, ni une fermeture. La ligne s'écrit en une instruction que la base
  valide elle-même ; si un autre programme a pris ce numéro, rien n'est écrit, et tout recommence depuis la nouvelle
  tête, dans les bornes de ``Retries``. **Une réponse perdue ne se recommence jamais** : la ligne est peut-être écrite,
  et l'événement s'inscrirait deux fois.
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
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Final, overload

from sqlalchemy import Connection, Engine, text

from traderia.core.signing import CanonicalizationError
from traderia.storage.chained_log import (
    GENESIS,
    TOMBSTONE_KIND,
    ChainedLog,
    ChainIntegrityError,
    Checkpoint,
    Record,
    check_checkpoint,
    is_tombstone,
    record_hash,
)

CHAIN_TABLES: Final = frozenset({"document_registry", "loss_budget_journal", "audit_events", "checkpoint_log"})
FREE_TABLES: Final = frozenset({"audit_events"})
_STREAM: Final = re.compile(r"^[a-z0-9][a-z0-9:._\-]{2,80}$")


class ChainBusyError(RuntimeError):
    """D'autres programmes ont pris le numéro suivant à chaque essai : rien n'est écrit."""


@dataclass(frozen=True, slots=True)
class Retries:
    """Reprises d'un ajout sans verrou dont le numéro vient d'être pris. ``times`` : ``None``, le temps seul borne."""

    seconds: float = 2.0
    times: int | None = None


SERVICE_RETRIES: Final = Retries(times=5)
"""Pour un service : la signature d'une fermeture ne vaut que 30 secondes, et l'audit ne doit pas les user."""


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
                text(
                    f"SELECT seq, prev_hash, hash, body_json FROM tia.{self._table} "  # noqa: S608 - table d'une liste fermée
                    "WHERE stream = :s AND seq < :n ORDER BY seq"  # sans verrou, d'autres lignes ont pu suivre
                ),
                {"s": self._stream, "n": self._count},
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
    """``retries`` et ``monotonic`` ne servent qu'aux ajouts sans verrou."""

    def __init__(
        self,
        engine: Engine,
        table: str,
        stream: str,
        *,
        retries: Retries = Retries(),
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        if table not in CHAIN_TABLES:
            raise ValueError(f"table chaînée inconnue : {table}")
        if not _STREAM.fullmatch(stream):
            raise ValueError(f"nom de flux invalide : {stream!r}")
        self._engine, self._table, self._stream = engine, table, stream
        self._retries, self._monotonic = retries, monotonic

    @property
    def name(self) -> str:
        return f"{self._table}/{self._stream}"

    @property
    def stream(self) -> str:
        return self._stream

    @property
    def table(self) -> str:
        return self._table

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
        """Sur l'audit, ``build`` peut être appelée plusieurs fois : seul son dernier résultat est écrit."""
        if self._table in FREE_TABLES:
            return self._append_free(build)
        with self._engine.begin() as connection:
            connection.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": advisory_key(self._table, self._stream)})
            record = self._next(connection, build)
            self._insert(connection, record)
            return record

    def _append_free(self, build: Callable[[Sequence[Record]], Mapping[str, Any]]) -> Record:
        started, taken = self._monotonic(), 0
        with self._engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            while True:
                record = self._next(connection, build)
                if self._insert(connection, record):
                    return record
                taken += 1
                limit = self._retries.times
                late = self._monotonic() - started >= self._retries.seconds
                if late or (limit is not None and taken > limit):
                    raise ChainBusyError(f"{self.name} : numéro pris {taken} fois de suite, rien n'est écrit")

    def _next(self, connection: Connection, build: Callable[[Sequence[Record]], Mapping[str, Any]]) -> Record:
        records = _Records(connection, self._table, self._stream, self.name)
        body = dict(build(records))
        last = records[-1] if len(records) else None
        seq = len(records)
        prev = last.hash if last is not None else GENESIS
        try:
            digest = record_hash(seq, prev, body)
        except CanonicalizationError as exc:
            raise ValueError("corps d'enregistrement non canonique") from exc
        return Record(seq=seq, prev=prev, body=body, hash=digest)

    def _insert(self, connection: Connection, record: Record) -> bool:
        """``False`` : ce numéro est déjà pris, et rien n'est écrit. Sous le verrou, cela n'arrive pas."""
        free = " ON CONFLICT (stream, seq) DO NOTHING" if self._table in FREE_TABLES else ""
        done = connection.execute(
            text(
                f"INSERT INTO tia.{self._table} (stream, seq, prev_hash, hash, body_json) "  # noqa: S608 - table d'une liste fermée
                f"VALUES (:stream, :seq, :prev, :hash, :body){free}"
            ),
            {
                "stream": self._stream,
                "seq": record.seq,
                "prev": record.prev,
                "hash": record.hash,
                "body": json.dumps(record.body, ensure_ascii=False, separators=(",", ":")),
            },
        )
        return done.rowcount == 1


@dataclass(frozen=True, slots=True)
class ImportResult:
    already_present: int
    imported: int
    head: Checkpoint | None
    proof: MigrationProof


@dataclass(frozen=True, slots=True)
class MigrationProof:
    """Preuve de migration, conservée dans ``tia.chain_migrations`` (ajout seul) et signée en point de contrôle
    ``migration:<table>:<flux>`` (seq = enregistrement final de migration du fichier, empreinte de celui-ci)."""

    target_table: str
    stream: str
    source_name: str
    source_sha256: str
    records: int
    head: Checkpoint | None
    tombstone: Checkpoint
    migrated_at: datetime

    @property
    def checkpoint_stream(self) -> str:
        return f"migration:{self.target_table}:{self.stream}"


def read_migration_proof(connection: Connection, table: str, stream: str) -> MigrationProof | None:
    row = connection.execute(
        text(
            "SELECT source_name, source_sha256, records, head_seq, head_hash, tombstone_seq, tombstone_hash, "
            "migrated_at FROM tia.chain_migrations WHERE target_table = :t AND stream = :s"
        ),
        {"t": table, "s": stream},
    ).one_or_none()
    if row is None:
        return None
    return MigrationProof(
        target_table=table,
        stream=stream,
        source_name=row.source_name,
        source_sha256=row.source_sha256,
        records=int(row.records),
        head=None if row.head_seq is None else Checkpoint(int(row.head_seq), row.head_hash),
        tombstone=Checkpoint(int(row.tombstone_seq), row.tombstone_hash),
        migrated_at=row.migrated_at,
    )


def migration_proofs(connection: Connection) -> list[MigrationProof]:
    rows = connection.execute(text("SELECT target_table, stream FROM tia.chain_migrations ORDER BY 1, 2")).all()
    return [p for t, st in rows if (p := read_migration_proof(connection, t, st)) is not None]


def _record_proof(admin: Engine, proof: MigrationProof) -> MigrationProof:
    """Inscrit la preuve (une seule par flux) ; une autre preuve déjà présente est un refus, jamais un écrasement."""
    with admin.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO tia.chain_migrations (target_table, stream, source_name, source_sha256, records, "
                "head_seq, head_hash, tombstone_seq, tombstone_hash, migrated_at) VALUES (:t, :s, :n, :sha, :r, "
                ":hs, :hh, :ts, :th, :at) ON CONFLICT (target_table, stream) DO NOTHING"
            ),
            {
                "t": proof.target_table,
                "s": proof.stream,
                "n": proof.source_name,
                "sha": proof.source_sha256,
                "r": proof.records,
                "hs": None if proof.head is None else proof.head.seq,
                "hh": None if proof.head is None else proof.head.hash,
                "ts": proof.tombstone.seq,
                "th": proof.tombstone.hash,
                "at": proof.migrated_at,
            },
        )
        stored = read_migration_proof(connection, proof.target_table, proof.stream)
    if stored is None or (stored.source_sha256, stored.tombstone, stored.head) != (
        proof.source_sha256,
        proof.tombstone,
        proof.head,
    ):
        raise ChainIntegrityError(f"{proof.target_table}/{proof.stream} : une autre migration est déjà enregistrée")
    return stored


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _split(records: list[Record], target: str, name: str) -> tuple[list[Record], Record | None]:
    """Sépare les enregistrements de données de l'enregistrement final de migration (s'il existe déjà)."""
    if not records or not is_tombstone(records[-1]):
        return records, None
    data, tombstone = records[:-1], records[-1]
    head = {"seq": data[-1].seq, "hash": data[-1].hash} if data else None
    if tombstone.body.get("migrated_to") != target or tombstone.body.get("head") != head:
        raise ChainIntegrityError(f"{name} : enregistrement final de migration vers une autre cible")
    return data, tombstone


def import_chained_log(
    source: Path,
    target: PgChainedStream,
    *,
    admin: Engine,
    taken_at: datetime,
    checkpoint: Checkpoint | None = None,
    check: Callable[[Record], None] | None = None,
) -> ImportResult:
    """Importe un journal fichier du jalon 1.1 dans un flux PostgreSQL, **à l'identique** : mêmes corps, mêmes
    séquences, mêmes empreintes (la tête PostgreSQL égale la tête du fichier). ``check`` revérifie chaque
    enregistrement avant toute écriture. Étapes, chacune reprenable sans doublon après une interruption :

    1. copie des enregistrements (la partie déjà copiée doit être un préfixe exact du fichier) ;
    2. ajout au fichier de l'**enregistrement final de migration** (chaîné : il refuse le fichier même sans
       marqueur) ;
    3. inscription de la **preuve de migration** dans ``tia.chain_migrations`` (ajout seul, une par flux), par
       ``admin`` (aucun service n'y écrit) ;
    4. marqueur ``.migrated.json`` et lecture seule ; le fichier n'est ni modifié ensuite ni supprimé.

    Tant que l'étape 3 n'est pas faite, aucun service n'ouvre ce flux (``truth.open_source_of_truth`` : migration
    incomplète). Une migration déjà enregistrée n'est jamais refaite : un fichier différent de celui importé (ancien
    registre restauré) est refusé. Les services qui écrivent dans ce journal doivent être arrêtés pendant l'import."""
    log = ChainedLog(source, allow_migrated=True)
    with admin.connect() as connection:
        existing_proof = read_migration_proof(connection, target.table, target.stream)
    if existing_proof is not None:
        if not source.exists() or _sha256_file(source) != existing_proof.source_sha256:
            raise ChainIntegrityError(
                f"{target.name} : déjà migré depuis {existing_proof.source_name} ; ce fichier est différent "
                "(ancien registre restauré ?) : aucun nouvel import"
            )
        _finish(log, source)
        return ImportResult(existing_proof.records, 0, existing_proof.head, existing_proof)
    records, tombstone = _split(log.read(checkpoint), target.checkpoint_id, source.name)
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
    if tombstone is None:
        body = {
            "kind": TOMBSTONE_KIND,
            "migrated_to": target.checkpoint_id,
            "migrated_at": taken_at.isoformat(),
            "head": None if head is None else {"seq": head.seq, "hash": head.hash},
        }

        def final(current: Sequence[Record]) -> Mapping[str, Any]:
            if len(current) != len(records):
                raise ChainIntegrityError(f"{source.name} : modifié pendant l'import, relancer l'import")
            return body

        tombstone = log.append(final)
    proof = _record_proof(
        admin,
        MigrationProof(
            target_table=target.table,
            stream=target.stream,
            source_name=source.name,
            source_sha256=_sha256_file(source),
            records=len(records),
            head=head,
            tombstone=Checkpoint(tombstone.seq, tombstone.hash),
            migrated_at=datetime.fromisoformat(str(tombstone.body["migrated_at"])),
        ),
    )
    _finish(log, source)
    return ImportResult(len(existing), len(records) - len(existing), head, proof)


def _finish(log: ChainedLog, source: Path) -> None:
    """Marqueur explicite et lecture seule (le journal reste lisible pour l'audit, jamais écrit)."""
    tombstone = log.read()[-1]
    if not log.migrated_marker.exists():
        log.migrated_marker.write_text(
            json.dumps({"tombstone": {"seq": tombstone.seq, "hash": tombstone.hash}, **tombstone.body}, indent=2),
            encoding="utf-8",
        )
    for path in (source, source.with_name(source.name + ".head")):
        if path.exists():
            path.chmod(stat.S_IREAD)  # lecture seule : conservé pour l'audit, plus jamais écrit
