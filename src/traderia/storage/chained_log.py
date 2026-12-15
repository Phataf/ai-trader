"""Journal chaîné en ajout seul, sur fichier JSON Lines (jalon 1.1 : registres anti-rejeu et audit local).

Chaque ligne : ``{"seq", "prev", "body", "hash"}`` avec ``hash = SHA-256(JSON canonique de seq, prev et body)`` et
``prev`` = empreinte de la ligne précédente (``GENESIS`` pour la première). La lecture vérifie toute la chaîne : une
ligne modifiée, supprimée, déplacée ou insérée est détectée. Une ancre de tête (``<fichier>.head``, écrite de façon
atomique après chaque ajout) détecte en plus la suppression des dernières lignes ; c'est une borne basse : une ancre
en retard (écriture empêchée un instant sous Windows) est admise et se rattrape à l'ajout suivant.

Concurrence : chaque lecture et chaque ajout se font sous un verrou exclusif de fichier entre processus
(``<fichier>.lock`` ; ``msvcrt`` sous Windows, ``fcntl`` ailleurs). ``append`` lit l'état vérifié, laisse l'appelant
décider (fonction ``build``) puis écrit, le tout sous le même verrou : la décision et l'écriture sont atomiques.

Écriture interrompue : une ligne est écrite d'un seul bloc, suivie d'un saut de ligne, puis ``fsync``. Un fragment
final sans saut de ligne est un ajout jamais confirmé à son appelant : la lecture l'ignore et l'ajout suivant le
retire. Aucune ligne confirmée n'est jamais réécrite.

Limites (voir l'ADR 0033) : la chaîne et l'ancre sont locales. Quelqu'un qui peut réécrire à la fois le journal et
l'ancre peut reconstruire une chaîne cohérente, ou restaurer une copie antérieure complète. Seul un point de contrôle
conservé ailleurs (``Checkpoint``) détecte ces deux cas ; les droits NTFS par compte de service les rendent plus
difficiles.

Migration vers PostgreSQL (jalon 1.2, ADR 0033) : le journal reçoit un **enregistrement final de migration**
(``TOMBSTONE_KIND``), chaîné comme les autres, puis un marqueur ``<fichier>.migrated.json`` et la lecture seule. Le
marqueur seul ne suffit pas : s'il est supprimé, l'enregistrement final suffit à refuser le journal ; le retirer
exige de tronquer le fichier, ce que détectent l'ancre de tête, la preuve de migration dans PostgreSQL et le point de
contrôle signé de la migration.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import IO, Any, Final, Protocol

from traderia.core.signing import CanonicalizationError, canonical_json, sha256_hex

GENESIS: Final = "0" * 64
TOMBSTONE_KIND: Final = "traderia.chain.migrated.v1"
LOCK_TIMEOUT_SECONDS: Final = 30.0


class ChainIntegrityError(Exception):
    """Journal altéré, incomplet ou illisible : l'état qu'il porte ne doit pas être utilisé."""


class MigratedLogError(ChainIntegrityError):
    """Journal fichier migré vers PostgreSQL (jalon 1.2) : il n'est plus la source de vérité et ne sert plus."""


class LockTimeoutError(TimeoutError):
    """Verrou de fichier non obtenu dans le délai."""


@dataclass(frozen=True, slots=True)
class Record:
    seq: int
    prev: str
    body: Mapping[str, Any]
    hash: str


@dataclass(frozen=True, slots=True)
class Checkpoint:
    """Point de contrôle conservé **hors** du journal (copie du propriétaire, notification, PostgreSQL au jalon 1.2) :
    l'enregistrement ``seq`` doit exister avec l'empreinte ``hash``. Il détecte ce que la chaîne et l'ancre locales ne
    peuvent pas voir : la restauration d'un état antérieur, ou la réécriture cohérente du journal et de son ancre."""

    seq: int
    hash: str

    @classmethod
    def parse(cls, text: str) -> Checkpoint:
        seq, _, digest = text.partition(":")
        if not seq.isdigit() or len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
            raise ValueError("point de contrôle attendu sous la forme <seq>:<empreinte sha256 hexadécimale>")
        return cls(int(seq), digest)

    def __str__(self) -> str:
        return f"{self.seq}:{self.hash}"


def check_checkpoint(records: Sequence[Record], checkpoint: Checkpoint, name: str) -> None:
    if checkpoint.seq >= len(records):
        raise ChainIntegrityError(f"{name} : plus court que le point de contrôle externe (état antérieur restauré ?)")
    if records[checkpoint.seq].hash != checkpoint.hash:
        raise ChainIntegrityError(f"{name} : enregistrement {checkpoint.seq} différent du point de contrôle (réécrit)")


def record_hash(seq: int, prev: str, body: Mapping[str, Any]) -> str:
    return sha256_hex(canonical_json({"seq": seq, "prev": prev, "body": dict(body)}))


@contextmanager
def file_lock(path: Path, timeout: float = LOCK_TIMEOUT_SECONDS) -> Iterator[None]:
    """Verrou exclusif entre processus sur ``path`` (créé au besoin, jamais supprimé)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        _acquire(handle, timeout)
        try:
            yield
        finally:
            _release(handle)


def _acquire(handle: IO[bytes], timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while True:
        try:
            if sys.platform == "win32":
                import msvcrt  # noqa: PLC0415

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl  # noqa: PLC0415

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError:
            if time.monotonic() >= deadline:
                raise LockTimeoutError(f"verrou {handle.name} non obtenu en {timeout} s") from None
            time.sleep(0.01)


def _release(handle: IO[bytes]) -> None:
    if sys.platform == "win32":
        import msvcrt  # noqa: PLC0415

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl  # noqa: PLC0415

        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _replace(source: str, target: Path, attempts: int = 20) -> None:
    """``os.replace`` avec reprises : sous Windows, un antivirus ou l'indexeur peut tenir la cible un instant."""
    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(0.05)


def _atomic_write(path: Path, data: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class ChainedStream(Protocol):
    """Flux chaîné en ajout seul : fichier (``ChainedLog``, jalon 1.1) ou table PostgreSQL (``PgChainedStream``, jalon
    1.2). Les registres, le suivi du budget global et l'audit ne connaissent que cette interface."""

    @property
    def name(self) -> str: ...

    def read(self, checkpoint: Checkpoint | None = None) -> list[Record]: ...

    def checkpoint(self) -> Checkpoint | None: ...

    def append(self, build: Callable[[Sequence[Record]], Mapping[str, Any]]) -> Record: ...


def is_tombstone(record: Record) -> bool:
    """Enregistrement final de migration vers PostgreSQL : après lui, le journal ne sert plus jamais."""
    return record.body.get("kind") == TOMBSTONE_KIND


class ChainedLog:
    """Journal fichier. Une fois migré vers PostgreSQL (enregistrement final de migration, marqueur
    ``<fichier>.migrated.json``), il est refusé en écriture comme en lecture : une seule source de vérité.
    ``allow_migrated=True`` permet seulement la relecture d'audit, jamais un ajout. ``lock_timeout`` borne l'attente
    du verrou de fichier, pour un appelant qui préfère un refus rapide (arrêt d'urgence)."""

    def __init__(self, path: Path, *, allow_migrated: bool = False, lock_timeout: float = LOCK_TIMEOUT_SECONDS) -> None:
        self.path = path
        self._lock = path.with_name(path.name + ".lock")
        self._head = path.with_name(path.name + ".head")
        self.migrated_marker = path.with_name(path.name + ".migrated.json")
        self._allow_migrated = allow_migrated
        self._lock_timeout = lock_timeout

    def _refuse_if_migrated(self, *, writing: bool) -> None:
        if self.migrated_marker.exists() and (writing or not self._allow_migrated):
            raise MigratedLogError(f"{self.path.name} : migré vers PostgreSQL, ce fichier n'est plus utilisé")

    @property
    def name(self) -> str:
        return self.path.name

    # --- lecture ----------------------------------------------------------------------------------------------------

    def read(self, checkpoint: Checkpoint | None = None) -> list[Record]:
        self._refuse_if_migrated(writing=False)
        with file_lock(self._lock, self._lock_timeout):
            records, _ = self._read_unlocked()
        if records and is_tombstone(records[-1]) and not self._allow_migrated:
            raise MigratedLogError(f"{self.path.name} : migré vers PostgreSQL (enregistrement final de migration)")
        if checkpoint is not None:
            check_checkpoint(records, checkpoint, self.path.name)
        return records

    def checkpoint(self) -> Checkpoint | None:
        """Tête actuelle, à recopier hors du poste (vérifiée avant d'être rendue)."""
        records = self.read()
        return Checkpoint(records[-1].seq, records[-1].hash) if records else None

    def _read_unlocked(self) -> tuple[list[Record], int]:
        """Enregistrements vérifiés et longueur en octets de la partie confirmée (sans fragment final)."""
        if not self.path.exists():
            if self._head.exists():
                raise ChainIntegrityError(f"{self.path.name} : journal absent mais ancre présente")
            return [], 0
        data = self.path.read_bytes()
        confirmed = data.rfind(b"\n") + 1  # tout ce qui suit le dernier saut de ligne est un ajout non confirmé
        records: list[Record] = []
        prev = GENESIS
        for number, raw in enumerate(data[:confirmed].splitlines(), start=1):
            record = self._parse(raw, number)
            if record.seq != len(records):
                raise ChainIntegrityError(f"{self.path.name}, ligne {number} : numéro de séquence inattendu")
            if record.prev != prev:
                raise ChainIntegrityError(f"{self.path.name}, ligne {number} : chaînage rompu")
            if record_hash(record.seq, record.prev, record.body) != record.hash:
                raise ChainIntegrityError(f"{self.path.name}, ligne {number} : empreinte invalide (ligne modifiée)")
            if records and is_tombstone(records[-1]):
                raise ChainIntegrityError(f"{self.path.name}, ligne {number} : écriture après la migration")
            records.append(record)
            prev = record.hash
        self._check_head(records)
        return records, confirmed

    def _parse(self, raw: bytes, number: int) -> Record:
        try:
            item = json.loads(raw)
            record = Record(seq=item["seq"], prev=item["prev"], body=item["body"], hash=item["hash"])
        except (ValueError, KeyError, TypeError) as exc:
            raise ChainIntegrityError(f"{self.path.name}, ligne {number} : ligne illisible") from exc
        if set(item) != {"seq", "prev", "body", "hash"} or not isinstance(record.body, dict):
            raise ChainIntegrityError(f"{self.path.name}, ligne {number} : forme inattendue")
        if not isinstance(record.seq, int) or not isinstance(record.prev, str) or not isinstance(record.hash, str):
            raise ChainIntegrityError(f"{self.path.name}, ligne {number} : forme inattendue")
        return record

    def _check_head(self, records: list[Record]) -> None:
        if not self._head.exists():
            if len(records) > 1:  # au plus un ajout entre l'écriture d'une ligne et celle de l'ancre
                raise ChainIntegrityError(f"{self.path.name} : ancre de tête absente")
            return
        try:
            head = json.loads(self._head.read_bytes())
            seq, digest = head["seq"], head["hash"]
        except (ValueError, KeyError, TypeError) as exc:
            raise ChainIntegrityError(f"{self.path.name} : ancre de tête illisible") from exc
        if not isinstance(seq, int) or seq >= len(records) or records[seq].hash != digest:
            raise ChainIntegrityError(f"{self.path.name} : ancre de tête incohérente (lignes finales supprimées ?)")
        # Des lignes au-delà de l'ancre sont admises : l'ancre est une borne basse (mise à jour après la ligne,
        # au mieux) ; elle détecte une suppression, pas un ajout, que seule une copie extérieure peut dater.

    # --- écriture ---------------------------------------------------------------------------------------------------

    def append(self, build: Callable[[Sequence[Record]], Mapping[str, Any]]) -> Record:
        """Ajoute ``build(records)`` sous verrou. Si ``build`` lève une exception, rien n'est écrit."""
        self._refuse_if_migrated(writing=True)
        with file_lock(self._lock, self._lock_timeout):
            records, confirmed = self._read_unlocked()
            if records and is_tombstone(records[-1]):
                raise MigratedLogError(f"{self.path.name} : migré vers PostgreSQL, aucun ajout possible")
            body = dict(build(records))
            seq = len(records)
            prev = records[-1].hash if records else GENESIS
            try:
                digest = record_hash(seq, prev, body)
            except CanonicalizationError as exc:
                raise ValueError("corps d'enregistrement non canonique") from exc
            line = json.dumps(
                {"seq": seq, "prev": prev, "body": body, "hash": digest}, ensure_ascii=False, separators=(",", ":")
            )
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("r+b" if self.path.exists() else "wb") as handle:
                handle.truncate(confirmed)  # retire un fragment final jamais confirmé
                handle.seek(confirmed)
                handle.write(line.encode("utf-8") + b"\n")
                handle.flush()
                os.fsync(handle.fileno())
            with suppress(OSError):  # la ligne est durable : une ancre en retard se rattrape à l'ajout suivant
                _atomic_write(self._head, json.dumps({"seq": seq, "hash": digest}).encode("ascii"))
            return Record(seq=seq, prev=prev, body=body, hash=digest)
